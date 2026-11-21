// The document-database workflow of workflow.py, run against SQLite,
// PostgreSQL and MongoDB with each engine's idiomatic features. Prints one JSON
// line per phase ({"status":0,"elapsed_ns":...}) in the same order as the
// native engine, after checking every answer.
//
//	common sqlite   <dir>      <rows> [reopen]
//	common postgres <dsn>      <rows> [reopen]
//	common mongo    <uri>      <rows> [reopen]
//	common baseline -          0        (start and exit: the driver's memory floor)
package main

import (
	"fmt"
	"os"
	"sort"
	"strconv"
	"time"
)

type doc struct {
	Customer int    `json:"customer" bson:"customer"`
	Qty      int    `json:"qty" bson:"qty"`
	Price    int    `json:"price" bson:"price"`
	Name     string `json:"name" bson:"name"`
}

type group struct{ Customer, Total, N int }

// Same fixture as workflow.py: key i, customer i%8, qty i%17, price 3.
func model(rows int) ([]string, []doc) {
	keys := make([]string, rows)
	docs := make([]doc, rows)
	for i := 0; i < rows; i++ {
		keys[i] = strconv.Itoa(i)
		docs[i] = doc{Customer: i % 8, Qty: i % 17, Price: 3, Name: "user" + strconv.Itoa(i)}
	}
	return keys, docs
}

func groupsOf(docs []doc) []group {
	m := map[int]*group{}
	for _, d := range docs {
		g := m[d.Customer]
		if g == nil {
			g = &group{Customer: d.Customer}
			m[d.Customer] = g
		}
		g.Total += d.Qty * d.Price
		g.N++
	}
	out := make([]group, 0, len(m))
	for _, g := range m {
		out = append(out, *g)
	}
	sort.Slice(out, func(a, b int) bool { return out[a].Customer < out[b].Customer })
	return out
}

func equal(a, b []group) bool {
	if len(a) != len(b) {
		return false
	}
	for i := range a {
		if a[i] != b[i] {
			return false
		}
	}
	return true
}

type event struct {
	Key string
	Doc doc
}

// engine is one database's version of the ten phases.
type engine interface {
	createCollection() error
	defineFields() error
	ingest(keys []string, docs []doc) error
	createComputed() error
	sourceAggregate() ([]group, error)
	maintainedAggregate() ([]group, error)
	replace(keys []string, docs []doc) error
	watch(expected int) ([]event, error)
	checkpoint() error
	close() error
}

func must(ok bool, format string, args ...any) {
	if !ok {
		fmt.Fprintf(os.Stderr, "check failed: "+format+"\n", args...)
		os.Exit(2)
	}
}

func phase(f func() error) {
	start := time.Now()
	if err := f(); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	fmt.Printf("{\"status\":0,\"elapsed_ns\":%d}\n", time.Since(start).Nanoseconds())
}

func main() {
	if len(os.Args) > 1 && os.Args[1] == "typed-reads" {
		if err := runTypedReads(os.Args[2:]); err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
		return
	}
	if len(os.Args) > 1 && os.Args[1] == "operations" {
		if err := runOperations(os.Args[2:]); err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
		return
	}
	if len(os.Args) < 4 {
		fmt.Fprintln(os.Stderr, "usage: common sqlite|postgres|mongo <target> <rows> [reopen]")
		os.Exit(64)
	}
	kind, target := os.Args[1], os.Args[2]
	if kind == "baseline" {
		// The driver's own memory floor: runtime and drivers loaded, no database work.
		return
	}
	rows, parseErr := strconv.Atoi(os.Args[3])
	if parseErr != nil || rows < 1 {
		fmt.Fprintln(os.Stderr, "rows must be a positive integer")
		os.Exit(64)
	}
	reopen := len(os.Args) > 4 && os.Args[4] == "reopen"
	var e engine
	var err error
	switch kind {
	case "sqlite":
		e, err = openSQLite(target, !reopen)
	case "postgres":
		e, err = openPostgres(target, !reopen)
	case "mongo":
		e, err = openMongo(target, !reopen)
	default:
		err = fmt.Errorf("unknown engine %q", kind)
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	keys, docs := model(rows)
	mutated := append([]doc(nil), docs...)
	m := rows / 10
	if m < 1 {
		m = 1
	}
	for i := 0; i < m; i++ {
		mutated[i].Qty++
	}
	initial, final := groupsOf(docs), groupsOf(mutated)

	if reopen {
		// Same two reads as the native reopen file: source aggregate and maintained totals.
		phase(func() error {
			g, err := e.sourceAggregate()
			must(err != nil || equal(g, final), "reopen source")
			return err
		})
		phase(func() error {
			g, err := e.maintainedAggregate()
			must(err != nil || equal(g, final), "reopen maintained")
			return err
		})
		must(e.close() == nil, "close")
		return
	}
	phase(e.createCollection)
	phase(e.defineFields)
	phase(func() error { return e.ingest(keys, docs) })
	// The source group must run before a matching maintained result exists.
	phase(func() error {
		g, err := e.sourceAggregate()
		must(err != nil || equal(g, initial), "source %v", g)
		return err
	})
	phase(e.createComputed)
	phase(func() error {
		g, err := e.maintainedAggregate()
		must(err != nil || equal(g, initial), "maintained %v", g)
		return err
	})
	phase(func() error { return e.replace(keys[:m], mutated[:m]) })
	phase(func() error {
		g, err := e.maintainedAggregate()
		must(err != nil || equal(g, final), "updated %v", g)
		return err
	})
	phase(func() error {
		events, err := e.watch(rows + m)
		if err != nil {
			return err
		}
		must(len(events) == rows+m, "watch events %d != %d", len(events), rows+m)
		latest := map[string]doc{}
		for _, ev := range events {
			latest[ev.Key] = ev.Doc
		}
		for i, k := range keys {
			must(latest[k] == mutated[i], "watch latest %s: %+v != %+v", k, latest[k], mutated[i])
		}
		return nil
	})
	phase(e.checkpoint)
	must(e.close() == nil, "close")
}
