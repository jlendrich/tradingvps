import json,sys
o=[x for x in json.load(open(sys.argv[1])) if x['all']['n']>=int(sys.argv[2] if len(sys.argv)>2 else 20)]
for x in sorted(o,key=lambda x:-x['all']['avg_r'])[:int(sys.argv[3]) if len(sys.argv)>3 else 12]:
    print(x['symbol'][:3],x['setup'][:16],'T' if x['trend'] else 'F',x['R'],'n',x['all']['n'],'avg',x['all']['avg_r'],'pf',x['all']['pf'],'dd',x['all']['dd_r'],'IS',x['is'].get('avg_r'),'OOS',x['oos'].get('avg_r'),x['oos']['n'],'L',x['long'].get('avg_r'),'S',x['short'].get('avg_r'))
