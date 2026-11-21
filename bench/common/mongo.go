package main

// MongoDB via the official Go driver on a one-node replica set (change streams
// need one). Writes use journaled write concern. MongoDB has no stored computed
// fields or live views, so each write computes `total` server-side with an
// update pipeline and refreshes the totals collection with $merge; the change
// feed is a native change stream opened when the collection is created.

import (
	"context"
	"fmt"
	"time"

	"go.mongodb.org/mongo-driver/bson"
	"go.mongodb.org/mongo-driver/mongo"
	"go.mongodb.org/mongo-driver/mongo/options"
	"go.mongodb.org/mongo-driver/mongo/writeconcern"
	"go.mongodb.org/mongo-driver/x/mongo/driver/connstring"
)

type mongoEngine struct {
	client *mongo.Client
	db     *mongo.Database
	orders *mongo.Collection
	stream *mongo.ChangeStream
}

var totalsPipeline = mongo.Pipeline{
	{{Key: "$group", Value: bson.D{{Key: "_id", Value: "$customer"}, {Key: "total", Value: bson.D{{Key: "$sum", Value: "$total"}}}, {Key: "n", Value: bson.D{{Key: "$sum", Value: 1}}}}}},
}

func openMongo(uri string, _ bool) (engine, error) {
	cs, err := connstring.ParseAndValidate(uri)
	if err != nil {
		return nil, err
	}
	client, err := mongo.Connect(bg, options.Client().ApplyURI(uri))
	if err != nil {
		return nil, err
	}
	wc := writeconcern.New(writeconcern.W(1), writeconcern.J(true))
	db := client.Database(cs.Database, options.Database().SetWriteConcern(wc))
	return &mongoEngine{client: client, db: db, orders: db.Collection("orders")}, client.Ping(bg, nil)
}

func (e *mongoEngine) createCollection() error {
	if err := e.db.CreateCollection(bg, "orders"); err != nil {
		return err
	}
	stream, err := e.orders.Watch(bg, mongo.Pipeline{}, options.ChangeStream().SetFullDocument(options.UpdateLookup))
	e.stream = stream
	return err
}

// No stored computed fields: `total` is computed by each write's update pipeline.
func (e *mongoEngine) defineFields() error { return nil }

// The driver splits large writes into requests. Keep them in a single
// journaled transaction and bound client-side model staging.
func (e *mongoEngine) writeBatch(count int, model func(int) (mongo.WriteModel, error)) error {
	if count == 0 {
		return nil
	}
	session, err := e.client.StartSession()
	if err != nil {
		return err
	}
	defer session.EndSession(bg)
	durable := options.Transaction().SetWriteConcern(writeconcern.New(writeconcern.WMajority(), writeconcern.J(true)))
	_, err = session.WithTransaction(bg, func(ctx mongo.SessionContext) (interface{}, error) {
		const chunk = 4096
		models := make([]mongo.WriteModel, 0, min(count, chunk))
		for first := 0; first < count; first += chunk {
			models = models[:0]
			for i := first; i < min(first+chunk, count); i++ {
				value, err := model(i)
				if err != nil {
					return nil, err
				}
				models = append(models, value)
			}
			if _, err := e.orders.BulkWrite(ctx, models, options.BulkWrite().SetOrdered(true)); err != nil {
				return nil, err
			}
		}
		return nil, nil
	}, durable)
	return err
}

func (e *mongoEngine) upsert(keys []string, docs []doc) error {
	return e.writeBatch(len(keys), func(i int) (mongo.WriteModel, error) {
		d := docs[i]
		update := mongo.Pipeline{
			{{Key: "$set", Value: bson.D{{Key: "customer", Value: d.Customer}, {Key: "qty", Value: d.Qty}, {Key: "price", Value: d.Price}, {Key: "name", Value: d.Name}}}},
			{{Key: "$set", Value: bson.D{{Key: "total", Value: bson.D{{Key: "$multiply", Value: bson.A{"$qty", "$price"}}}}}}},
		}
		return mongo.NewUpdateOneModel().SetFilter(bson.D{{Key: "_id", Value: keys[i]}}).SetUpdate(update).SetUpsert(true), nil
	})
}

func (e *mongoEngine) refreshTotals() error {
	pipeline := append(mongo.Pipeline{}, totalsPipeline...)
	pipeline = append(pipeline, bson.D{{Key: "$merge", Value: bson.D{{Key: "into", Value: "totals"}, {Key: "whenMatched", Value: "replace"}}}})
	cursor, err := e.orders.Aggregate(bg, pipeline)
	if err != nil {
		return err
	}
	return cursor.Close(bg)
}

func (e *mongoEngine) ingest(keys []string, docs []doc) error { return e.upsert(keys, docs) }

func (e *mongoEngine) replace(keys []string, docs []doc) error {
	if err := e.upsert(keys, docs); err != nil {
		return err
	}
	return e.refreshTotals()
}

func (e *mongoEngine) createComputed() error { return e.refreshTotals() }

func decodeGroups(cursor *mongo.Cursor, err error) ([]group, error) {
	if err != nil {
		return nil, err
	}
	var raw []struct {
		ID    int `bson:"_id"`
		Total int `bson:"total"`
		N     int `bson:"n"`
	}
	if err := cursor.All(bg, &raw); err != nil {
		return nil, err
	}
	out := make([]group, len(raw))
	for i, r := range raw {
		out[i] = group{r.ID, r.Total, r.N}
	}
	return out, nil
}

func (e *mongoEngine) sourceAggregate() ([]group, error) {
	pipeline := append(mongo.Pipeline{}, totalsPipeline...)
	pipeline = append(pipeline, bson.D{{Key: "$sort", Value: bson.D{{Key: "_id", Value: 1}}}})
	return decodeGroups(e.orders.Aggregate(bg, pipeline))
}

func (e *mongoEngine) maintainedAggregate() ([]group, error) {
	return decodeGroups(e.db.Collection("totals").Find(bg, bson.D{}, options.Find().SetSort(bson.D{{Key: "_id", Value: 1}})))
}

func (e *mongoEngine) watch(expected int) ([]event, error) {
	if e.stream == nil {
		return nil, fmt.Errorf("no change stream")
	}
	ctx, cancel := context.WithTimeout(bg, 10*time.Minute)
	defer cancel()
	out := make([]event, 0, expected)
	for len(out) < expected && e.stream.Next(ctx) {
		var ev struct {
			Key struct {
				ID string `bson:"_id"`
			} `bson:"documentKey"`
			Doc doc `bson:"fullDocument"`
		}
		if err := e.stream.Decode(&ev); err != nil {
			return nil, err
		}
		out = append(out, event{ev.Key.ID, ev.Doc})
	}
	return out, e.stream.Err()
}

func (e *mongoEngine) checkpoint() error {
	return e.client.Database("admin").RunCommand(bg, bson.D{{Key: "fsync", Value: 1}}).Err()
}

func (e *mongoEngine) close() error {
	if e.stream != nil {
		e.stream.Close(bg)
	}
	return e.client.Disconnect(bg)
}
