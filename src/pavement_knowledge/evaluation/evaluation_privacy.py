"""Reversible in-memory de-identification for explicitly authorized evaluation API calls."""
import json
import hashlib
import hmac
from functools import lru_cache
from pathlib import Path
import re

STAKE_FIELDS={'start_stake_m','end_stake_m','raw_start_stake','raw_end_stake','起点桩号','终点桩号'}
NAME_FIELDS={'路段名称','二级单位','收费站间断面','桥梁隧道名称','桥梁名称','隧道名称','构造物名称',
             'bridge_tunnel_name','route_display_name','桥隧名称','项目名称','管养单位'}
ROADS=['广云','云罗','新博','新阳东','新阳西','河惠莞','G80_GUANGYUN','S51_YUNLUO','G0422_XINBO',
       'S6_HEHUIGUAN','G2518_YUNLUO','S14_XINYANG_EAST','S14_XINYANG_WEST']


GENERIC_NAMES={'路基','桥梁','隧道','主线','匝道','小桥','中桥','大桥','特大桥','特长隧道',
               '无','未知','未提供','沥青','水泥','unknown','none','not_applicable_or_unspecified'}


@lru_cache(maxsize=1)
def known_identifiers():
    database=Path(__file__).resolve().parents[3]/'databases/pavement_knowledge.duckdb'
    if not database.exists():return ()
    import duckdb
    db=duckdb.connect(str(database),read_only=True)
    fields=['二级单位','管养单位','收费站间断面','桥隧名称','路段名称']
    expressions=','.join("json_extract_string(raw_values_json, '$.\""+f+"\"')" for f in fields)
    try:
        rows=db.execute('select distinct unnest(['+expressions+']) from source_records').fetchall()
        return tuple(sorted({r[0] for r in rows if r[0] and len(r[0])>=2 and r[0] not in GENERIC_NAMES}))
    finally:db.close()


class EvaluationPrivacy:
    def __init__(self,payload,identity_key=b''):
        self.identity_key=identity_key
        self.mapping={}
        for name in ROADS+['G80','S51','G0422','S6','G2518','S14']:
            self.add(name,'标识')
        for name,code,rid in [('广云','G80','G80_GUANGYUN'),('云罗','S51','S51_YUNLUO'),
            ('云罗','G2518','G2518_YUNLUO'),('新博','G0422','G0422_XINBO'),
            ('新阳东','S14','S14_XINYANG_EAST'),('新阳西','S14','S14_XINYANG_WEST'),('河惠莞','S6','S6_HEHUIGUAN')]:
            self.mapping[name+' '+code]=self.mapping[name]+' '+self.mapping[code]
            self.mapping[name+'_'+code]=self.mapping[name]+'_'+self.mapping[code]
            self.mapping[rid]=self.mapping[code]+'-'+self.mapping[name]
        self.stakes=set()
        def visit(value):
            if isinstance(value,dict):
                for key,item in value.items():
                    if key in NAME_FIELDS and isinstance(item,str) and item.strip() and item not in GENERIC_NAMES:self.add(item,'地名')
                    if key in STAKE_FIELDS and item is not None:
                        try:self.stakes.add(float(item))
                        except (ValueError,TypeError):pass
                    visit(item)
            elif isinstance(value,list):
                for item in value:visit(item)
            elif isinstance(value,str):
                for match in re.finditer(r'K\s*(\d+)\s*\+\s*(\d{1,3}(?:\.\d+)?)',value,re.I):
                    num=int(match[1])*1000+float(match[2]);self.stakes.add(num)
                    new=num+1000000
                    label=f'K{int(new)//1000}+{new%1000:03g}'
                    self.mapping[match[0]]=label
                for match in re.finditer(r'data/(?:raw|standard|processed)/[^\n。；，\"\s]+',value):self.add(match[0],'来源')
                for match in re.finditer(r'(?:CASE_(?:PAR|SUB)_MEVT_|SREC_|INSP_|CGRP_|EBLK_|(?:G\d+|S\d+)_[A-Z_]+_(?:UP|DOWN)_)[A-Z0-9_]+',value):self.add(match[0],'记录')
        for value in known_identifiers():self.add(value,'地名')
        visit(payload)
        text=json.dumps(payload,ensure_ascii=False)
        for name in ROADS:
            if name in text:self.add(name,'路段')
        for code in re.findall(r'(?<![A-Z0-9])(?:G\d{2,4}|S\d{1,3})(?![A-Z0-9])',text):self.add(code,'路线')

    def add(self,value,kind):
        if value not in self.mapping:
            token=hmac.new(self.identity_key,value.encode(),hashlib.sha256).hexdigest()[:12]
            self.mapping[value]='匿名'+token

    def string(self,value,restore=False):
        pairs=[(alias,original) for original,alias in self.mapping.items()] if restore else list(self.mapping.items())
        for original,replacement in sorted(pairs,key=lambda p:len(p[0]),reverse=True):
            value=value.replace(original,replacement)
        if not restore:
            def shift_range(match):
                a,b=float(match[1]),float(match[2])
                if a>=10000 and b>=10000 and a in self.stakes and b in self.stakes:
                    return f'{a+1000000:g}–{b+1000000:g}'
                return match[0]
            return re.sub(r'(?<![\d.])(\d+(?:\.\d+)?)\s*[–—-]\s*(\d+(?:\.\d+)?)(?![\d.])(?=\s*(?:m\b|米))',shift_range,value)
        for stake in sorted((v for v in self.stakes if v>=10000),reverse=True):
            src=stake+1000000 if restore else stake
            target=stake if restore else stake+1000000
            # Only registered stake values are shifted; metric values retain their units and meaning.
            value=re.sub(r'(?<![\d.])'+re.escape(f'{src:g}')+r'(?:\.0+)?(?![\d.])',f'{target:g}',value)
        return value

    def transform(self,value,restore=False):
        if isinstance(value,str):return self.string(value,restore)
        if isinstance(value,list):return [self.transform(v,restore) for v in value]
        if isinstance(value,dict):
            result={}
            for key,item in value.items():
                if key in STAKE_FIELDS and type(item) in (int,float):
                    result[key]=item-1000000 if restore else item+1000000
                elif key in STAKE_FIELDS and isinstance(item,str) and re.fullmatch(r'\d+(?:\.\d+)?',item):
                    digits=len(item.split('.')[1]) if '.' in item else 0
                    number=float(item)+(-1000000 if restore else 1000000)
                    result[key]=f'{number:.{digits}f}'
                else:result[key]=self.transform(item,restore)
            return result
        return value

    def audit(self,sanitized):
        text=json.dumps(sanitized,ensure_ascii=False)
        if re.search(r'data/(?:raw|standard)/',text):raise ValueError('unmasked source path')
        for name in ROADS:
            if name in text:raise ValueError('unmasked road identity')
        return {'mask_version':2,'identifier_mappings':len(self.mapping),'stake_values':len(self.stakes),
                'raw_file_upload':False,'road_names_present':False,'raw_source_paths_present':False}
