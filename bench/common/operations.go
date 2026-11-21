package main

// Run the embedded operation fixture used by the zetaDB CLI. Every adapter
// returns complete documents; the runner checks them after the timers stop.
import (
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"time"
)

const operationIndex = "by_sku"

type operationCommand struct {
	Op           string             `json:"op"`
	Key          string             `json:"key"`
	Document     json.RawMessage    `json:"document"`
	Operations   []operationCommand `json:"operations"`
	Filter       json.RawMessage    `json:"filter"`
	RequireIndex bool               `json:"requireIndex"`
	Limit        int                `json:"limit"`
	Benchmark    bool               `json:"benchmark"`
}

type operationRecord struct {
	Key      string          `json:"key"`
	Document json.RawMessage `json:"document"`
}

type operationPlan struct {
	Access string `json:"access"`
	Index  string `json:"index"`
}

type operationFind struct {
	Records []operationRecord `json:"records"`
	HasMore bool              `json:"hasMore"`
	Plan    operationPlan     `json:"plan"`
}

type operationStore interface {
	create() error
	batch([]operationCommand) error
	get(string) (json.RawMessage, error)
	find(operationCommand) (operationFind, error)
	index() error
	checkpoint() error
	close() error
}

func openOperationStore(engine, dir string) (operationStore, error) {
	switch engine {
	case "postgres":
		e, err := openPostgres(dir, false)
		if err != nil {
			return nil, err
		}
		return &postgresOperations{pgEngine: e.(*pgEngine)}, nil
	case "mongo":
		e, err := openMongo(dir, false)
		if err != nil {
			return nil, err
		}
		return &mongoOperations{mongoEngine: e.(*mongoEngine)}, nil
	case "sqlite":
		if err := os.MkdirAll(dir, 0o755); err != nil {
			return nil, err
		}
		e, err := openSQLite(filepath.Clean(dir), true)
		if err != nil {
			return nil, err
		}
		return &sqliteOperations{db: e.(*sqliteEngine).db, statements: make(map[string]*sql.Stmt)}, nil
	default:
		return nil, fmt.Errorf("unknown operations engine %q", engine)
	}
}

func runOperations(args []string) (err error) {
	if len(args) != 3 {
		return errors.New("usage: common operations sqlite|postgres|mongo TARGET COMMANDS.json")
	}
	data, err := os.ReadFile(args[2])
	if err != nil {
		return err
	}
	var commands []operationCommand
	if err := json.Unmarshal(data, &commands); err != nil {
		return err
	}
	store, err := openOperationStore(args[0], args[1])
	if err != nil {
		return err
	}
	defer func() { err = errors.Join(err, store.close()) }()
	enc := json.NewEncoder(os.Stdout)
	for i, c := range commands {
		var value any
		status := 0
		start := time.Now()
		switch c.Op {
		case "create_collection":
			err = store.create()
		case "batch":
			err = store.batch(c.Operations)
		case "get":
			var raw json.RawMessage
			raw, err = store.get(c.Key)
			if raw == nil {
				status = 404
			} else {
				value = raw
			}
		case "find":
			value, err = store.find(c)
		case "create_index":
			err = store.index()
		case "checkpoint":
			err = store.checkpoint()
		default:
			return fmt.Errorf("unsupported operation %q", c.Op)
		}
		elapsed := time.Since(start).Nanoseconds()
		if err != nil {
			return fmt.Errorf("command %d (%s): %w", i, c.Op, err)
		}
		row := map[string]any{"status": status, "value": value}
		if c.Benchmark {
			row["elapsed_ns"] = elapsed
		}
		if err := enc.Encode(row); err != nil {
			return err
		}
	}
	return nil
}

func runTypedReads(args []string) (err error) {
	if len(args) != 4 || (args[3] != "hit" && args[3] != "miss") {
		return errors.New("usage: common typed-reads sqlite|postgres|mongo TARGET KEYS.json hit|miss")
	}
	data, err := os.ReadFile(args[2])
	if err != nil {
		return err
	}
	var keys []string
	if err := json.Unmarshal(data, &keys); err != nil {
		return err
	}
	store, err := openOperationStore(args[0], args[1])
	if err != nil {
		return err
	}
	defer func() { err = errors.Join(err, store.close()) }()

	var get func(int) (json.RawMessage, error)
	switch e := store.(type) {
	case *sqliteOperations:
		stmt, err := e.statement(sqlitePrimaryGet)
		if err != nil {
			return err
		}
		get = func(i int) (json.RawMessage, error) {
			return sqliteOperationGet(stmt, keys[i])
		}
	default:
		get = func(i int) (json.RawMessage, error) { return store.get(keys[i]) }
	}
	hit := args[3] == "hit"
	for i := range keys {
		value, err := get(i)
		if err != nil || (value != nil) != hit {
			return fmt.Errorf("key %d did not match warm-up mode %q: %v", i, args[3], err)
		}
	}
	values := make([]json.RawMessage, len(keys))
	start := time.Now()
	for i := range keys {
		values[i], err = get(i)
		if err != nil {
			return err
		}
	}
	elapsed := time.Since(start).Nanoseconds()
	type result struct {
		Status int             `json:"status"`
		Value  json.RawMessage `json:"value"`
	}
	rows := make([]result, len(values))
	for i, value := range values {
		status := 0
		if value == nil {
			status = 404
		}
		rows[i] = result{status, value}
	}
	return json.NewEncoder(os.Stdout).Encode(map[string]any{"elapsed_ns": elapsed, "results": rows})
}

type sqliteOperations struct {
	db         *sql.DB
	statements map[string]*sql.Stmt
}

func (e *sqliteOperations) create() error {
	_, err := e.db.Exec(`CREATE TABLE orders (key TEXT PRIMARY KEY, doc TEXT NOT NULL)`)
	return err
}

func (e *sqliteOperations) batch(commands []operationCommand) error {
	tx, err := e.db.Begin()
	if err != nil {
		return err
	}
	defer tx.Rollback()
	statements := make(map[string]*sql.Stmt)
	for _, c := range commands {
		stmt := statements[c.Op]
		if stmt == nil {
			query := "DELETE FROM orders WHERE key = ?"
			if c.Op == "upsert" {
				query = "INSERT INTO orders (key, doc) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET doc = excluded.doc"
			} else if c.Op != "delete" {
				return fmt.Errorf("unsupported batch operation %q", c.Op)
			}
			stmt, err = tx.Prepare(query)
			if err != nil {
				return err
			}
			defer stmt.Close()
			statements[c.Op] = stmt
		}
		if c.Op == "upsert" {
			_, err = stmt.Exec(c.Key, string(c.Document))
		} else {
			_, err = stmt.Exec(c.Key)
		}
		if err != nil {
			return err
		}
	}
	return tx.Commit()
}

func (e *sqliteOperations) statement(query string) (*sql.Stmt, error) {
	if stmt := e.statements[query]; stmt != nil {
		return stmt, nil
	}
	stmt, err := e.db.Prepare(query)
	if err == nil {
		e.statements[query] = stmt
	}
	return stmt, err
}

const sqlitePrimaryGet = `SELECT doc FROM orders WHERE key = ?`

func (e *sqliteOperations) get(key string) (json.RawMessage, error) {
	stmt, err := e.statement(sqlitePrimaryGet)
	if err != nil {
		return nil, err
	}
	return sqliteOperationGet(stmt, key)
}

func sqliteOperationGet(stmt *sql.Stmt, key string) (json.RawMessage, error) {
	var value string
	err := stmt.QueryRow(key).Scan(&value)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, nil
	}
	return json.RawMessage(value), err
}

const sqliteIndexLookup = `SELECT key, doc FROM orders INDEXED BY by_sku WHERE json_extract(doc, '$.sku') = ? ORDER BY key LIMIT ?`

type operationFilter struct {
	SKU      *string `json:"sku"`
	Customer *int    `json:"customer"`
	Qty      *struct {
		GTE int `json:"$gte"`
	} `json:"qty"`
}

func parseOperationFilter(c operationCommand) (operationFilter, error) {
	var filter operationFilter
	if len(c.Filter) > 0 {
		if err := json.Unmarshal(c.Filter, &filter); err != nil {
			return filter, err
		}
	}
	switch {
	case c.RequireIndex && filter.SKU != nil && filter.Customer == nil && filter.Qty == nil:
	case !c.RequireIndex && filter.SKU == nil && (filter.Customer == nil) == (filter.Qty == nil):
	default:
		return filter, errors.New("unsupported operations fixture filter")
	}
	return filter, nil
}

func (e *sqliteOperations) find(c operationCommand) (operationFind, error) {
	filter, err := parseOperationFilter(c)
	if err != nil {
		return operationFind{}, err
	}
	result := operationFind{Records: make([]operationRecord, 0), Plan: operationPlan{Access: "collection-scan"}}
	query := `SELECT key, doc FROM orders ORDER BY key LIMIT ?`
	args := []any{c.Limit + 1}
	if c.RequireIndex && filter.SKU != nil {
		query = sqliteIndexLookup
		args = []any{*filter.SKU, c.Limit + 1}
		result.Plan = operationPlan{"index-filter", operationIndex}
		// The untimed first lookup checks that this is an index search, not a scan.
		if e.statements[query] == nil {
			var id, parent, unused int
			var detail string
			if err := e.db.QueryRow("EXPLAIN QUERY PLAN "+query, args...).Scan(&id, &parent, &unused, &detail); err != nil {
				return result, err
			}
			if !strings.Contains(detail, "SEARCH") || !strings.Contains(detail, operationIndex) {
				return result, fmt.Errorf("expected secondary-index search, got %s", detail)
			}
		}
	} else if filter.Customer != nil && filter.Qty != nil {
		query = `SELECT key, doc FROM orders WHERE json_extract(doc, '$.customer') = ? AND json_extract(doc, '$.qty') >= ? ORDER BY key LIMIT ?`
		args = []any{*filter.Customer, filter.Qty.GTE, c.Limit + 1}
	}
	stmt, err := e.statement(query)
	if err != nil {
		return result, err
	}
	rows, err := stmt.Query(args...)
	if err != nil {
		return result, err
	}
	defer rows.Close()
	for rows.Next() {
		if len(result.Records) == c.Limit {
			result.HasMore = true
			break
		}
		var key, value string
		if err := rows.Scan(&key, &value); err != nil {
			return result, err
		}
		result.Records = append(result.Records, operationRecord{key, json.RawMessage(value)})
	}
	return result, rows.Err()
}

func (e *sqliteOperations) index() error {
	_, err := e.db.Exec(`CREATE UNIQUE INDEX by_sku ON orders (json_extract(doc, '$.sku'))`)
	return err
}

func (e *sqliteOperations) checkpoint() error {
	_, err := e.db.Exec(`PRAGMA wal_checkpoint(TRUNCATE)`)
	return err
}

func (e *sqliteOperations) close() error {
	var err error
	for _, stmt := range e.statements {
		err = errors.Join(err, stmt.Close())
	}
	return errors.Join(err, e.db.Close())
}
