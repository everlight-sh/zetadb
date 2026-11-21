package main

// SQLite (C library via go-sqlite3): WAL with synchronous=FULL, one
// transaction per write phase, a generated column for the computed field,
// row triggers for the maintained totals and the change log.

import (
	"database/sql"
	"encoding/json"
	"path/filepath"

	_ "github.com/mattn/go-sqlite3"
)

type sqliteEngine struct{ db *sql.DB }

func openSQLite(dir string, _ bool) (engine, error) {
	db, err := sql.Open("sqlite3", "file:"+filepath.Join(dir, "db.sqlite")+"?_journal_mode=WAL&_synchronous=FULL&_foreign_keys=off")
	if err != nil {
		return nil, err
	}
	db.SetMaxOpenConns(1)
	return &sqliteEngine{db}, db.Ping()
}

func (e *sqliteEngine) exec(statements ...string) error {
	for _, s := range statements {
		if _, err := e.db.Exec(s); err != nil {
			return err
		}
	}
	return nil
}

func (e *sqliteEngine) createCollection() error {
	return e.exec(
		`CREATE TABLE orders (key TEXT PRIMARY KEY, doc TEXT NOT NULL)`,
		`CREATE TABLE changes (seq INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL, doc TEXT NOT NULL)`,
		`CREATE TRIGGER orders_log_insert AFTER INSERT ON orders BEGIN INSERT INTO changes(key, doc) VALUES (new.key, new.doc); END`,
		`CREATE TRIGGER orders_log_update AFTER UPDATE ON orders BEGIN INSERT INTO changes(key, doc) VALUES (new.key, new.doc); END`,
	)
}

func (e *sqliteEngine) defineFields() error {
	return e.exec(`ALTER TABLE orders ADD COLUMN total INTEGER GENERATED ALWAYS AS (json_extract(doc, '$.qty') * json_extract(doc, '$.price')) STORED`)
}

func (e *sqliteEngine) upsert(keys []string, docs []doc) error {
	tx, err := e.db.Begin()
	if err != nil {
		return err
	}
	stmt, err := tx.Prepare(`INSERT INTO orders(key, doc) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET doc = excluded.doc`)
	if err != nil {
		tx.Rollback()
		return err
	}
	for i, k := range keys {
		b, _ := json.Marshal(docs[i])
		if _, err := stmt.Exec(k, string(b)); err != nil {
			tx.Rollback()
			return err
		}
	}
	stmt.Close()
	return tx.Commit()
}

func (e *sqliteEngine) ingest(keys []string, docs []doc) error  { return e.upsert(keys, docs) }
func (e *sqliteEngine) replace(keys []string, docs []doc) error { return e.upsert(keys, docs) }

func (e *sqliteEngine) createComputed() error {
	tx, err := e.db.Begin()
	if err != nil {
		return err
	}
	for _, s := range []string{
		`CREATE TABLE totals (customer INTEGER PRIMARY KEY, total INTEGER NOT NULL, n INTEGER NOT NULL)`,
		`INSERT INTO totals SELECT json_extract(doc, '$.customer'), sum(total), count(*) FROM orders GROUP BY 1`,
		`CREATE TRIGGER totals_insert AFTER INSERT ON orders BEGIN
		   INSERT INTO totals VALUES (json_extract(new.doc, '$.customer'), new.total, 1)
		   ON CONFLICT(customer) DO UPDATE SET total = total + excluded.total, n = n + 1; END`,
		`CREATE TRIGGER totals_update AFTER UPDATE ON orders BEGIN
		   UPDATE totals SET total = total - old.total, n = n - 1 WHERE customer = json_extract(old.doc, '$.customer');
		   INSERT INTO totals VALUES (json_extract(new.doc, '$.customer'), new.total, 1)
		   ON CONFLICT(customer) DO UPDATE SET total = total + excluded.total, n = n + 1; END`,
		`CREATE TRIGGER totals_delete AFTER DELETE ON orders BEGIN
		   UPDATE totals SET total = total - old.total, n = n - 1 WHERE customer = json_extract(old.doc, '$.customer'); END`,
	} {
		if _, err := tx.Exec(s); err != nil {
			tx.Rollback()
			return err
		}
	}
	return tx.Commit()
}

func (e *sqliteEngine) groups(query string) ([]group, error) {
	rows, err := e.db.Query(query)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var out []group
	for rows.Next() {
		var g group
		if err := rows.Scan(&g.Customer, &g.Total, &g.N); err != nil {
			return nil, err
		}
		out = append(out, g)
	}
	return out, rows.Err()
}

func (e *sqliteEngine) sourceAggregate() ([]group, error) {
	return e.groups(`SELECT json_extract(doc, '$.customer') AS c, sum(total), count(*) FROM orders GROUP BY c ORDER BY c`)
}

func (e *sqliteEngine) maintainedAggregate() ([]group, error) {
	return e.groups(`SELECT customer, total, n FROM totals ORDER BY customer`)
}

func (e *sqliteEngine) watch(int) ([]event, error) {
	rows, err := e.db.Query(`SELECT key, doc FROM changes ORDER BY seq`)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var out []event
	for rows.Next() {
		var k, raw string
		if err := rows.Scan(&k, &raw); err != nil {
			return nil, err
		}
		var d doc
		if err := json.Unmarshal([]byte(raw), &d); err != nil {
			return nil, err
		}
		out = append(out, event{k, d})
	}
	return out, rows.Err()
}

func (e *sqliteEngine) checkpoint() error { return e.exec(`PRAGMA wal_checkpoint(TRUNCATE)`) }
func (e *sqliteEngine) close() error      { return e.db.Close() }
