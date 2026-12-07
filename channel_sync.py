import json,re,urllib.request,html,time,sys
import youtube_tv as yt
import epg
SOURCES=['https://gist.githubusercontent.com/mackid1993/23db779149d9559b562bd8b8160953da/raw/youtubetv-NYC.json','https://community.getchannels.com/t/adbtuner-youtube-tv-guide/43450.json']
def norm(s): return re.sub('[^a-z0-9]','',s.lower())
ALIASES={'accn':'ACC Network','btn':'Big Ten Network','b1gnetwork':'Big Ten Network','sec':'SEC Network','secn':'SEC Network','golf':'Golf Channel','nfl':'NFL Network','nba':'NBA TV','foxsports1':'FS1','foxsports2':'FS2','food':'Food Network','natgeo':'National Geographic','nationalgeographicchannel':'National Geographic','disney':'Disney Channel','foxbusinessnetwork':'Fox Business','fbn':'Fox Business','paramount':'Paramount Network','historychannel':'History','eentertainment':'E!','comedycentralchannel':'Comedy Central'}
def rows(obj):
    if isinstance(obj,list):
        for x in obj: yield from rows(x)
    elif isinstance(obj,dict):
        if isinstance(obj.get('name'),str) and isinstance(obj.get('url'),str): yield obj
        for v in obj.values(): yield from rows(v)
    elif isinstance(obj,str) and 'tv.youtube.com/watch/' in obj:
        for m in re.finditer(r'\{[^{}]{0,3000}\}',html.unescape(obj)):
            try: r=json.loads(m.group())
            except ValueError: continue
            if 'name' in r and 'url' in r: yield r

def sync():
    names={norm(n):n for n in epg.NATIONAL}; names.update({k:v for k,v in ALIASES.items() if v in epg.NATIONAL})
    candidates={}; errors=[]; successful=0
    for url in SOURCES:
        try:
            with urllib.request.urlopen(urllib.request.Request(url,headers={'User-Agent':'MobileRemote/1.0'}),timeout=25) as r:
                raw=r.read(4000001)
            if len(raw)>4000000: raise ValueError('source too large')
            found=list(rows(json.loads(raw))); successful+=1
            for row in found:
                name=row['name']; key=norm(name); channel=names.get(key) or names.get(re.sub(r'hd$','',key))
                market='*'
                if not channel:
                    for m, affiliates in yt.AFFILIATES.items():
                        for n, label in affiliates.items():
                            call=label.split()[0].lower()
                            if re.search(r'\b'+re.escape(call)+r'\b',name.lower()) and not (call=='krqe'):
                                channel=n;market=m
                if not channel: continue
                try: vid=yt.video_id(row['url'])
                except ValueError: continue
                candidates.setdefault((market,channel),set()).add(vid)
        except Exception as e: errors.append(str(e))
    added=0; conflicts=[]
    with yt.connect() as c:
        for (market,channel),ids in sorted(candidates.items()):
            if len(ids)!=1: conflicts.append(channel);continue
            added+=c.execute('INSERT OR IGNORE INTO mappings VALUES (?,?,?,?,?)',(market,channel,next(iter(ids)),'imported',int(time.time()))).rowcount
    return {'added':added,'sources':successful,'conflicts':conflicts,'errors':errors}
if __name__=='__main__': print(json.dumps(sync(),indent=2))
