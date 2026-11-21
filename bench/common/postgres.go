package main

// PostgreSQL via pgx: JSONB documents, a stored generated column for the
// computed field, one transaction per write phase (unnest + ON CONFLICT), and
// statement-level triggers with transition tables for the maintained totals and
// the change log. Durability is the server default (fsync, synchronous_commit).

import (
	"context"
	"encoding/json"

	"github.com/jackc/pgx/v5"
)

type pgEngine struct{ conn *pgx.Conn }

var bg = context.Background()

func openPostgres(dsn string, _ bool) (engine, error) {
	conn, err := pgx.Connect(bg, dsn)
	if err != nil {
		return nil, err
	}
	return &pgEngine{conn}, nil
}

func (e *pgEngine) exec(statements ...string) error {
	for _, s := range statements {
		if _, err := e.conn.Exec(bg, s); err != nil {
			return err
		}
	}
	return nil
}

func (e *pgEngine) createCollection() error {
	return e.exec(
		`CREATE TABLE orders (key text PRIMARY KEY, doc jsonb NOT NULL)`,
		`CREATE TABLE changes (seq bigserial PRIMARY KEY, key text NOT NULL, doc jsonb NOT NULL)`,
		`CREATE FUNCTION log_changes() RETURNS trigger LANGUAGE plpgsql AS $$
		 BEGIN INSERT INTO changes(key, doc) SELECT key, doc FROM new_rows; RETURN NULL; END $$`,
		`CREATE TRIGGER orders_log_insert AFTER INSERT ON orders REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION log_changes()`,
		`CREATE TRIGGER orders_log_update AFTER UPDATE ON orders REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION log_changes()`,
	)
}

func (e *pgEngine) defineFields() error {
	return e.exec(`ALTER TABLE orders ADD COLUMN total integer GENERATED ALWAYS AS ((doc->>'qty')::int * (doc->>'price')::int) STORED`)
}

func (e *pgEngine) upsert(keys []string, docs []doc) error {
	raw := make([]string, len(docs))
	for i, d := range docs {
		b, _ := json.Marshal(d)
		raw[i] = string(b)
	}
	tx, err := e.conn.Begin(bg)
	if err != nil {
		return err
	}
	if _, err := tx.Exec(bg, `INSERT INTO orders(key, doc) SELECT * FROM unnest($1::text[], $2::jsonb[])
	                          ON CONFLICT (key) DO UPDATE SET doc = EXCLUDED.doc`, keys, raw); err != nil {
		tx.Rollback(bg)
		return err
	}
	return tx.Commit(bg)
}

func (e *pgEngine) ingest(keys []string, docs []doc) error  { return e.upsert(keys, docs) }
func (e *pgEngine) replace(keys []string, docs []doc) error { return e.upsert(keys, docs) }

func (e *pgEngine) createComputed() error {
	tx, err := e.conn.Begin(bg)
	if err != nil {
		return err
	}
	for _, s := range []string{
		`CREATE TABLE totals (customer integer PRIMARY KEY, total bigint NOT NULL, n bigint NOT NULL)`,
		`INSERT INTO totals SELECT (doc->>'customer')::int, sum(total), count(*) FROM orders GROUP BY 1`,
		`CREATE FUNCTION totals_insert() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN
		   INSERT INTO totals SELECT (doc->>'customer')::int, sum(total), count(*) FROM new_rows GROUP BY 1
		   ON CONFLICT (customer) DO UPDATE SET total = totals.total + EXCLUDED.total, n = totals.n + EXCLUDED.n;
		   RETURN NULL; END $$`,
		`CREATE FUNCTION totals_update() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN
		   INSERT INTO totals SELECT c, sum(t), sum(k) FROM (
		     SELECT (doc->>'customer')::int AS c, -total AS t, -1 AS k FROM old_rows
		     UNION ALL SELECT (doc->>'customer')::int, total, 1 FROM new_rows) d GROUP BY c
		   ON CONFLICT (customer) DO UPDATE SET total = totals.total + EXCLUDED.total, n = totals.n + EXCLUDED.n;
		   RETURN NULL; END $$`,
		`CREATE TRIGGER totals_after_insert AFTER INSERT ON orders REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION totals_insert()`,
		`CREATE TRIGGER totals_after_update AFTER UPDATE ON orders REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION totals_update()`,
	} {
		if _, err := tx.Exec(bg, s); err != nil {
			tx.Rollback(bg)
			return err
		}
	}
	return tx.Commit(bg)
}

func (e *pgEngine) groups(query string) ([]group, error) {
	rows, err := e.conn.Query(bg, query)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var out []group
	for rows.Next() {
		var c int32
		var t, n int64
		if err := rows.Scan(&c, &t, &n); err != nil {
			return nil, err
		}
		out = append(out, group{int(c), int(t), int(n)})
	}
	return out, rows.Err()
}

func (e *pgEngine) sourceAggregate() ([]group, error) {
	return e.groups(`SELECT (doc->>'customer')::int AS c, sum(total)::bigint, count(*) FROM orders GROUP BY c ORDER BY c`)
}

func (e *pgEngine) maintainedAggregate() ([]group, error) {
	return e.groups(`SELECT customer, total, n FROM totals ORDER BY customer`)
}

func (e *pgEngine) watch(int) ([]event, error) {
	rows, err := e.conn.Query(bg, `SELECT key, doc::text FROM changes ORDER BY seq`)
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

func (e *pgEngine) checkpoint() error { return e.exec(`CHECKPOINT`) }
func (e *pgEngine) close() error      { return e.conn.Close(bg) }
