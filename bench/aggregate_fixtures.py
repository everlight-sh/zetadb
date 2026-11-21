"""Independent small-document encoder and integer aggregation model."""
import hashlib,json,struct
from pathlib import Path

def document(i):
    row={'id':i,'category':(i*17+3)%64,'customer':(i*37+7)%4096,'amount':(i*7919)%2001-1000,'active':int(i%5!=0)}
    if i%37==0:del row['amount']
    elif i%31==0:row['amount']=None
    if i%101==0:row['category']=None
    if i%127==0:del row['customer']
    return row

def encode(row,rotation=0):
    items=list(row.items());items=items[rotation%max(1,len(items)):]+items[:rotation%max(1,len(items))]
    data=bytearray();offsets=[]
    for name,value in items:
        offsets.append(len(data));name=name.encode();data+=bytes([len(name)])+name
        data+=b'\x01' if value is None else b'\x03'+struct.pack('<q',value)
    return bytes(data)+b''.join(struct.pack('<H',o) for o in offsets)+bytes([len(items)])

def generate(path,n):
    digest=hashlib.sha256()
    with Path(path).open('wb',buffering=2**20) as file:
        for i in range(n):
            value=encode(document(i),i);record=struct.pack('<I',len(value))+i.to_bytes(8,'big')+value
            file.write(record);digest.update(record)
    return digest.hexdigest()

def plans():
    out=[]
    for state,cases in [(0,[('global','', '',0),('category-active','category','active',1),('customer','customer','',0),('selective','category','amount',900)]),(2,[('category-active','category','active',1),('global','','',0)]),(3,[('category-active','category','active',1),('customer','customer','',0)])]:
        for label,group,field,minimum in cases:
            pipeline=[]
            if field:pipeline.append({'$match':{field:{'$gte':minimum}}})
            pipeline += [{'$group':{'_id':'$'+group if group else None,'n':{'$sum':1},'numeric':{'$countNonNull':'$amount'},'sum':{'$sum':'$amount'},'min':{'$min':'$amount'},'max':{'$max':'$amount'},'avg':{'$avg':'$amount'}}},{'$sort':{'_id':1}}]
            out.append({'phase':f'aggregate-{label}-state{state}','group':group,'value':'amount','filter':field,'minimum':minimum,'max_groups':65536,'state':state,'repeats':3 if state==0 else 1,'pipeline':pipeline})
    return out

def model(n,plan):
    groups={}
    for key in range(n):
        if plan['state']>=2 and key%10==7 and key<n//10*10:continue
        i=(key+1)%n if plan['state']>=2 and key%10==3 and key<n//10*10 else key
        row=document(i)
        if plan['filter'] and (row.get(plan['filter']) is None or row[plan['filter']]<plan['minimum']):continue
        key=row.get(plan['group']) if plan['group'] else None
        group=groups.setdefault(key,{'id':key,'n':0,'numeric':0,'sum':0,'min':None,'max':None,'avg':None});group['n']+=1
        value=row.get(plan['value'])
        if value is not None:
            group['numeric']+=1;group['sum']+=value;group['min']=value if group['min'] is None else min(group['min'],value);group['max']=value if group['max'] is None else max(group['max'],value)
    for group in groups.values():
        if group['numeric']:group['avg']=group['sum']/group['numeric']
    return sorted(groups.values(),key=lambda row:(row['id'] is not None,row['id'] or 0))
