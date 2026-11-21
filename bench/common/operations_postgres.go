package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"strings"

	"github.com/jackc/pgx/v5"
)

type postgresOperations struct {
	*pgEngine
	indexChecked bool
}

func (e *postgresOperations) create() error {
	return e.exec(`CREATE TABLE orders (key text COLLATE "C" PRIMARY KEY, doc jsonb NOT NULL)`)
}

func (e *postgresOperations) batch(commands []operationCommand) error {
	if len(commands) == 0 {
		return nil
	}
	keys := make([]string, len(commands))
	mode := commands[0].Op
	for i, command := range commands {
		if command.Op != mode {
			return errors.New("expected a uniform operations fixture batch")
		}
		keys[i] = command.Key
	}
	switch mode {
	case "upsert":
		docs := make([]string, len(commands))
		for i, command := range commands {
			docs[i] = string(command.Document)
		}
		_, err := e.conn.Exec(bg, `INSERT INTO orders SELECT * FROM unnest($1::text[], $2::jsonb[])
			ON CONFLICT (key) DO UPDATE SET doc = EXCLUDED.doc`, keys, docs)
		return err
	case "delete":
		_, err := e.conn.Exec(bg, `DELETE FROM orders WHERE key = ANY($1::text[])`, keys)
		return err
	default:
		return fmt.Errorf("unsupported batch operation %q", mode)
	}
}

func (e *postgresOperations) get(key string) (json.RawMessage, error) {
	var value string
	err := e.conn.QueryRow(bg, `SELECT doc::text FROM orders WHERE key = $1`, key).Scan(&value)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, nil
	}
	return json.RawMessage(value), err
}

const postgresIndexLookup = `SELECT key, doc::text FROM orders WHERE doc->>'sku' = $1 LIMIT $2`

func (e *postgresOperations) find(command operationCommand) (operationFind, error) {
	filter, err := parseOperationFilter(command)
	result := operationFind{Records: []operationRecord{}, Plan: operationPlan{Access: "collection-scan"}}
	if err != nil {
		return result, err
	}
	query := `SELECT key, doc::text FROM orders ORDER BY key LIMIT $1`
	args := []any{command.Limit + 1}
	if filter.SKU != nil {
		query = postgresIndexLookup
		args = []any{*filter.SKU, command.Limit + 1}
		result.Plan = operationPlan{"index-filter", operationIndex}
		if !e.indexChecked {
			rows, err := e.conn.Query(bg, "EXPLAIN (COSTS OFF) "+query, args...)
			if err != nil {
				return result, err
			}
			lines, err := pgx.CollectRows(rows, pgx.RowTo[string])
			if err != nil {
				return result, err
			}
			if !strings.Contains(strings.Join(lines, "\n"), "using "+operationIndex) {
				return result, fmt.Errorf("expected PostgreSQL secondary-index lookup, got %v", lines)
			}
			e.indexChecked = true
		}
	} else if filter.Customer != nil {
		query = `SELECT key, doc::text FROM orders
			WHERE (doc->>'customer')::int = $1 AND (doc->>'qty')::int >= $2 ORDER BY key LIMIT $3`
		args = []any{*filter.Customer, filter.Qty.GTE, command.Limit + 1}
	}
	rows, err := e.conn.Query(bg, query, args...)
	if err != nil {
		return result, err
	}
	defer rows.Close()
	for rows.Next() {
		if len(result.Records) == command.Limit {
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

func (e *postgresOperations) index() error {
	return e.exec(`CREATE UNIQUE INDEX by_sku ON orders ((doc->>'sku'))`)
}
