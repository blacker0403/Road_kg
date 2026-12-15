"""Read the configured DeepSeek account availability before billable evaluation stages."""
import json
from pathlib import Path
import urllib.request

from pavement_knowledge.config import find_project_root,load_llm_settings


def check():
    cfg=load_llm_settings(find_project_root())
    endpoint=cfg['base_url'].rstrip('/').removesuffix('/v1')+'/user/balance'
    request=urllib.request.Request(endpoint,headers={'Authorization':'Bearer '+cfg['api_key']})
    with urllib.request.urlopen(request,timeout=15) as response:
        data=json.loads(response.read())
    return {'available':bool(data['is_available']),'balances':data.get('balance_infos',[])}


if __name__=='__main__':
    result=check()
    print(json.dumps(result,ensure_ascii=False))
    if not result['available']:raise SystemExit('DeepSeek account balance is unavailable; resume after funding.')
