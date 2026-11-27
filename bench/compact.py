"""Lossless public observation/action encoding used by batched direct play.
No strategy, omitted public facts or truth input.
"""
import copy
import json

def wire(value):return json.dumps(value,separators=(',',':'),ensure_ascii=False)

def rows(items):
    if not items:return {'fields':[],'rows':[]}
    fields=list(items[0]);assert all(set(x)==set(fields) for x in items)
    return {'fields':fields,'rows':[[x[k] for k in fields]for x in items]}

def unrows(value):return [dict(zip(value['fields'],r)) for r in value['rows']]

def pack(observation,legal):
    obs=copy.deepcopy(observation);tiles=obs.pop('tiles');players=obs.pop('players')
    known=[(i,t)for i,t in enumerate(tiles)if t['explored']]
    fog=next((dict(t,x=0,y=0)for t in tiles if not t['explored']),None)
    if any(dict(t,x=0,y=0)!=fog for t in tiles if not t['explored']):
        raise ValueError('noncanonical fog must be sent without this encoding')
    tile_rows=[];units=[];improvements=[]
    for i,t in known:
        t=dict(t);unit=t.pop('unit');improvement=t.pop('improvement')
        tile_rows.append(dict(index=i,**t))
        if unit is not None:units.append(dict(index=i,**unit))
        if improvement is not None:improvements.append(dict(index=i,**improvement))
    types=[];actions=[]
    for command in legal:
        assert len(command)==1
        name,value=next(iter(command.items()));assert isinstance(value,dict)
        signature=[name,list(value)]
        if signature not in types:types.append(signature)
        actions.append([types.index(signature),*value.values()])
    return {'format':'public-columns-v1','state':obs,'players':rows(players),
            'fog':fog,'tiles':rows(tile_rows),'units':rows(units),'improvements':rows(improvements),
            'action_types':types,'actions':actions}

def unpack(packet):
    obs=copy.deepcopy(packet['state']);width=obs['global']['width'];height=obs['global']['height']
    fog=packet['fog'];tiles=[dict(copy.deepcopy(fog or {}),x=i%width,y=i//width)for i in range(width*height)]
    for t in unrows(packet['tiles']):
        i=t.pop('index');tiles[i]=dict(t,unit=None,improvement=None)
    for kind in ('units','improvements'):
        for v in unrows(packet[kind]):
            i=v.pop('index');tiles[i]['unit' if kind=='units' else 'improvement']=v
    obs['tiles']=tiles;obs['players']=unrows(packet['players'])
    legal=[]
    for row in packet['actions']:
        name,fields=packet['action_types'][row[0]];legal.append({name:dict(zip(fields,row[1:]))})
    return obs,legal

def diff(before,after,path=()):
    if before==after:return []
    if isinstance(before,dict) and isinstance(after,dict) and before.keys()==after.keys():
        return [change for k in after for change in diff(before[k],after[k],(*path,k))]
    if isinstance(before,list) and isinstance(after,list) and len(before)==len(after):
        return [change for i in range(len(after)) for change in diff(before[i],after[i],(*path,i))]
    return [[list(path),after]]

def patch(before,changes):
    out=copy.deepcopy(before)
    for path,value in changes:
        if not path:out=copy.deepcopy(value);continue
        target=out
        for k in path[:-1]:target=target[k]
        target[path[-1]]=copy.deepcopy(value)
    return out
