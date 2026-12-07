import json, re, sqlite3, time
from pathlib import Path
from urllib.parse import urlsplit, parse_qs
import epg
STATE = Path.home()/'.local/state/mobile-remote/youtube_tv'
DB = STATE/'channels.db'
LOCAL = set(epg.NETWORKS)
AFFILIATES = {'Denver': {'ABC':'KMGH 7','CBS':'KCNC 4','NBC':'KUSA 9','FOX':'KDVR 31'}, 'Albuquerque': {'ABC':'KOAT 7','CBS':'KRQE 13','NBC':'KOB 4','FOX':'KRQE 13.2'}}

def video_id(value):
    value = str(value).strip()
    if re.fullmatch(r'[A-Za-z0-9_-]{11}', value): return value
    u = urlsplit(value)
    if u.scheme == 'https' and u.hostname == 'tv.youtube.com':
        candidate = u.path.removeprefix('/watch/') if u.path.startswith('/watch/') else parse_qs(u.query).get('v',[''])[0] if u.path == '/watch' else ''
        if re.fullmatch(r'[A-Za-z0-9_-]{11}',candidate): return candidate
    raise ValueError('Enter a YouTube TV watch URL or 11-character ID')

def market_name(value):
    if not isinstance(value,str) or not re.fullmatch(r'[A-Za-z0-9 ._-]{1,64}',value): raise ValueError('Invalid market')
    return value.strip()

def scope(channel, market):
    if channel not in LOCAL and channel not in epg.NATIONAL: raise ValueError('Unknown channel')
    return market_name(market) if channel in LOCAL else '*'

def connect():
    STATE.mkdir(parents=True,exist_ok=True)
    c=sqlite3.connect(DB,timeout=10)
    c.row_factory=sqlite3.Row
    c.execute('CREATE TABLE IF NOT EXISTS mappings (market TEXT, channel TEXT, video_id TEXT NOT NULL, status TEXT NOT NULL, updated INTEGER NOT NULL, PRIMARY KEY(market,channel))')
    c.execute('CREATE TABLE IF NOT EXISTS profiles (market TEXT PRIMARY KEY)')
    c.execute('CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY)')
    with c:
        for m in ('Denver','Albuquerque',epg.config()['market']): c.execute('INSERT OR IGNORE INTO profiles VALUES (?)',(m,))
        if not c.execute("SELECT 1 FROM meta WHERE key='migrated'").fetchone():
            old=Path(__file__).with_name('youtube_tv_channels.json')
            if old.exists():
                for name,value in json.loads(old.read_text()).items():
                    if name in epg.NATIONAL:
                        c.execute('INSERT OR IGNORE INTO mappings VALUES (?,?,?,?,?)',('*',name,video_id(value),'verified' if name=='ESPN' and value=='UBsv3sM_DH4' else 'imported',int(time.time())))
            c.execute("INSERT INTO meta VALUES ('migrated')")
    return c

def lookup(channel,market=None):
    market=market or epg.config()['market']
    with connect() as c:
        row=c.execute('SELECT video_id FROM mappings WHERE market=? AND channel=?',(scope(channel,market),channel)).fetchone()
    if not row: raise ValueError(f'No tuning ID for {channel}. Open Settings → Channel Manager.')
    return row[0]

def listing(market):
    market=market_name(market)
    with connect() as c:
        rows={r['channel']:dict(r) for r in c.execute('SELECT * FROM mappings WHERE market IN (?,?)',('*',market))}
        profiles=[r[0] for r in c.execute('SELECT market FROM profiles ORDER BY market')]
    names=sorted(set(epg.NETWORKS+epg.NATIONAL),key=lambda n:(n not in LOCAL,n))
    available={x['name'] for x in epg.channels()}
    return {'ok':True,'market':market,'guide_market':epg.config()['market'],'profiles':profiles,'channels':[{'channel':n,'affiliate':AFFILIATES.get(market,{}).get(n,''),'local':n in LOCAL,'in_guide':n in available and (n not in LOCAL or market==epg.config()['market']),**rows.get(n,{})} for n in names]}

def save(data):
    market=market_name(data.get('market'))
    channel=data.get('channel')
    action=data.get('action')
    key=scope(channel,market) if action!='profile' else None
    with connect() as c:
        c.execute('INSERT OR IGNORE INTO profiles VALUES (?)',(market,))
        if action=='profile': return
        if action=='delete': c.execute('DELETE FROM mappings WHERE market=? AND channel=?',(key,channel)); return
        if action not in ('save','verify'): raise ValueError('Unknown action')
        value=video_id(data.get('value',''))
        c.execute('INSERT OR REPLACE INTO mappings VALUES (?,?,?,?,?)',(key,channel,value,'verified' if action=='verify' else 'saved',int(time.time())))

def export_rows():
    with connect() as c: return [dict(r) for r in c.execute('SELECT * FROM mappings ORDER BY market,channel')]

def import_rows(rows):
    if not isinstance(rows,list) or len(rows)>500: raise ValueError('Invalid backup')
    clean=[]
    for r in rows:
        n=r['channel']; m=scope(n,r['market'] if n in LOCAL else 'Denver')
        clean.append((m,n,video_id(r['video_id']),'imported',int(time.time())))
    with connect() as c:
        c.executemany('INSERT OR IGNORE INTO mappings VALUES (?,?,?,?,?)',clean)
        c.executemany('INSERT OR IGNORE INTO profiles VALUES (?)',[(r[0],) for r in clean if r[0]!='*'])
