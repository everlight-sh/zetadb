"""The document workflow every engine runs, and the answers it must give."""


def fixtures(count):
    """Commands for the native CLI, the grouped totals before and after the
    replacements, and the final documents by key."""
    def c(op, collection='orders', **args): return {'op': op, 'collection': collection, 'benchmark': True, **args}
    model = {str(i): {'customer': i % 8, 'qty': i % 17, 'price': 3, 'name': 'user' + str(i)} for i in range(count)}
    group = {'$group': {'_id': '$customer', 'total': {'$sum': '$total'}, 'n': {'$count': {}}}}
    commands = [c('create_collection'), c('define_fields', fields={'total': {'$multiply': ['$qty', '$price']}}),
                c('batch', operations=[c('upsert', key=k, document=v) for k, v in model.items()]),
                c('aggregate', pipeline=[group, {'$sort': {'_id': 1}}]),
                c('create_computed', 'totals', source='orders', pipeline=[group]),
                c('aggregate', 'totals', pipeline=[{'$sort': {'_id': 1}}])]

    def groups():
        out = {}
        for value in model.values():
            row = out.setdefault(value['customer'], {'_id': value['customer'], 'total': 0, 'n': 0})
            row['total'] += value['qty'] * value['price']; row['n'] += 1
        return sorted(out.values(), key=lambda value: value['_id'])
    initial = groups()
    mutations = []
    for i in range(max(1, count // 10)):
        key = str(i); model[key] = {**model[key], 'qty': model[key]['qty'] + 1}
        mutations.append(c('upsert', key=key, document=model[key]))
    commands += [c('batch', operations=mutations),
                 c('aggregate', 'totals', pipeline=[{'$sort': {'_id': 1}}]),
                 c('watch', after=1, limit=count + len(mutations), expected_events=count + len(mutations)), c('checkpoint')]
    return commands, initial, groups(), model
