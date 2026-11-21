package main

import (
	"encoding/json"
	"errors"
	"fmt"

	"go.mongodb.org/mongo-driver/bson"
	"go.mongodb.org/mongo-driver/mongo"
	"go.mongodb.org/mongo-driver/mongo/options"
)

type mongoOperations struct{ *mongoEngine }

func (e *mongoOperations) create() error { return e.db.CreateCollection(bg, "orders") }

func (e *mongoOperations) batch(commands []operationCommand) error {
	return e.writeBatch(len(commands), func(i int) (mongo.WriteModel, error) {
		command := commands[i]
		key := bson.D{{Key: "_id", Value: command.Key}}
		switch command.Op {
		case "upsert":
			var doc bson.D
			if err := bson.UnmarshalExtJSON(command.Document, false, &doc); err != nil {
				return nil, err
			}
			replacement := append(key, bson.E{Key: "doc", Value: doc})
			return mongo.NewReplaceOneModel().SetFilter(key).SetReplacement(replacement).SetUpsert(true), nil
		case "delete":
			return mongo.NewDeleteOneModel().SetFilter(key), nil
		default:
			return nil, fmt.Errorf("unsupported batch operation %q", command.Op)
		}
	})
}

func mongoOperationDocument(row bson.Raw) (json.RawMessage, error) {
	doc, ok := row.Lookup("doc").DocumentOK()
	if !ok {
		return nil, errors.New("missing MongoDB operation document")
	}
	return bson.MarshalExtJSON(doc, false, false)
}

func (e *mongoOperations) get(key string) (json.RawMessage, error) {
	row, err := e.orders.FindOne(bg, bson.D{{Key: "_id", Value: key}}).Raw()
	if errors.Is(err, mongo.ErrNoDocuments) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	return mongoOperationDocument(row)
}

func (e *mongoOperations) find(command operationCommand) (operationFind, error) {
	filter, err := parseOperationFilter(command)
	result := operationFind{Records: []operationRecord{}, Plan: operationPlan{Access: "collection-scan"}}
	if err != nil {
		return result, err
	}
	query := bson.D{}
	opts := options.Find().SetLimit(int64(command.Limit + 1))
	switch {
	case filter.SKU != nil:
		query = bson.D{{Key: "doc.sku", Value: *filter.SKU}}
		opts.SetHint(operationIndex)
		result.Plan = operationPlan{"index-filter", operationIndex}
	case filter.Customer != nil:
		query = bson.D{{Key: "doc.customer", Value: *filter.Customer},
			{Key: "doc.qty", Value: bson.D{{Key: "$gte", Value: filter.Qty.GTE}}}}
		opts.SetSort(bson.D{{Key: "_id", Value: 1}})
	default:
		opts.SetSort(bson.D{{Key: "_id", Value: 1}})
	}
	rows, err := e.orders.Find(bg, query, opts)
	if err != nil {
		return result, err
	}
	defer rows.Close(bg)
	for rows.Next(bg) {
		if len(result.Records) == command.Limit {
			result.HasMore = true
			break
		}
		key, ok := rows.Current.Lookup("_id").StringValueOK()
		if !ok {
			return result, errors.New("missing MongoDB operation key")
		}
		doc, err := mongoOperationDocument(rows.Current)
		if err != nil {
			return result, err
		}
		result.Records = append(result.Records, operationRecord{key, doc})
	}
	return result, rows.Err()
}

func (e *mongoOperations) index() error {
	_, err := e.orders.Indexes().CreateOne(bg, mongo.IndexModel{Keys: bson.D{{Key: "doc.sku", Value: 1}},
		Options: options.Index().SetName(operationIndex).SetUnique(true)})
	return err
}
