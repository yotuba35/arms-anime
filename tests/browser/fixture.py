"""Fictional library and an API-only test server with no recording clients."""
import json
import sys
from datetime import datetime,timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

import uvicorn
from arms.admin_api import Access
from arms.admin_engine import Engine
from arms.api import app
from arms.demo import seed
from arms.identity import key
from arms.program_content import observe as observe_program_content
from arms.sources import JST
from arms.store import connect,publish

TITLES = [
    ('星降る港の夜話','ファンタジー','お気に入り'), ('月灯り郵便航路','日常・コメディ','お気に入り'),
    ('北風楽団','音楽・アイドル','優先'), ('砂時計と渡り鳥','ミステリー','録画'),
    ('ミント彗星観測部','SF・ロボット','未設定'), ('雲上灯台の手紙','ファンタジー','おまかせ'),
    ('雨宿りの劇場','恋愛','録画'), ('青い約束','スポーツ','低優先'),
    ('朝焼けのアトリエ','日常・コメディ','未設定'), ('灯台守の銀時計','ミステリー','優先'),
    ('花吹雪の庭','歴史','除外'), ('余白の宇宙','SF・ロボット','おまかせ'),
    ('上空三千メートル','スポーツ','未設定'), ('消えた坂道','サスペンス','未設定'),
    ('夜をほどく鍵','ホラー','未設定'), ('七色の切符','異世界','未設定'),
    ('木曜日にさよなら','恋愛','未設定'), ('霧の公園','ホラー','未設定'),
    ('冬の紙飛行機','日常・コメディ','未設定'), ('風鈴工房','歴史','未設定'),
    ('旅する本屋','ファンタジー','未設定'), ('放課後の展望台','SF・ロボット','未設定'),
    ('海底の忘れ物','ミステリー','未設定'), ('黎明の手帳','冒険','未設定'),
    ('琥珀川のほとり','恋愛','未設定'), ('小雨の合唱部','音楽・アイドル','未設定'),
    ('真夜中のティールーム','日常・コメディ','未設定'),
    ('丘の上の試合','スポーツ','未設定'), ('時刻表の余白','ミステリー','未設定'),
]
POLICIES={'お気に入り':'favorite','優先':'priority','録画':'record','おまかせ':'automatic','低優先':'low','除外':'exclude'}


def create(folder):
    seed(folder)
    now=datetime.now(JST)
    eng=Engine(folder)
    eng.initialize()
    (folder/'STOP_BOOKING').touch()
    with connect(eng.path) as db, db:
        db.execute("INSERT INTO catalog_series VALUES ('s:fictional','宵待ち航路シリーズ')")
        db.execute("INSERT INTO series_preferences VALUES ('s:fictional','priority')")
        report=json.loads(db.execute("SELECT report FROM dry_runs ORDER BY id DESC LIMIT 1").fetchone()[0])
        rows=[json.loads(raw) for raw, in db.execute("SELECT assessment FROM broadcasts")]
        records=[]
        for i,(title,genre,policy) in enumerate(TITLES):
            norm=key(title)
            work="epg:"+norm
            series="s:fictional" if i in {0,1,5} else None
            db.execute("INSERT INTO catalog_works(id,title,series_id,policy,scope) VALUES (?,?,?,?,?) "
                       "ON CONFLICT(id) DO UPDATE SET policy=excluded.policy,series_id=excluded.series_id,scope=excluded.scope",
                       (work,title,series,POLICIES.get(policy),'all'))
            alias='Star Harbor' if i==0 else f'架空ライブラリ {i+1}'
            meta={'aliases':[alias],'facts':[{'kind':'genre','value':genre,'confidence':'high','evidence':'架空の作品資料'}]}
            if i==0:
                meta['summary']='潮の満ち引きに合わせて灯る港町で、古い観測日誌を手にした少女が、夜空から届く手紙の謎を追う。'
            db.execute("INSERT INTO catalog_observations VALUES (?,'fixture',?,?)",(work,json.dumps(meta),now.isoformat()))
            identity={'title':title,'normalized_title':norm,'episode':'3','season':'1',
                      'confidence':'high','subtitle':'灯りをたどって','variant':'standard'}
            start=now+timedelta(days=1,hours=i)
            rows.append({'program_id':200+i,'work_id':work,'name':f'{title} #3','channel':'架空・翠波テレビ',
                'channel_id':1,'channel_type':'GR','start_at':start.isoformat(),'end_at':(start+timedelta(minutes=30)).isoformat(),
                'classification':'anime','identity':identity,'decision':'reserved' if i==0 else 'candidate',
                'evidence':['架空の番組表'],'access':{'eligibility':'eligible'}})
            if i in {0,1,2,6}:
                for episode in ('1','2'):
                    records.append({'id':800+i*2+int(episode),'name':f'{title} #{episode}','channel':'架空・翠波テレビ',
                        'startAt':int((now-timedelta(days=int(episode))).timestamp()*1000),'status':'recorded',
                        'recording_state':'success','encoding_state':'success',
                        'identity':identity|{'episode':episode,'subtitle':'夕凪'} })
            if i in {0,4,8}:
                season={'title':title,'season':'1','source':'epg','start':start.isoformat(),
                    'release_month':now.replace(day=1).isoformat(),'first_detected':now.isoformat(),
                    'channel':'架空・翠波テレビ','epg_start':start.isoformat(),'confidence':'high','reception':'eligible'}
                db.execute("INSERT INTO premieres VALUES (?,?,?)",(f'preview-{i}',work,json.dumps(season)))
        content_row = next(row for row in rows if row["program_id"] == 200)
        observe_program_content(db, [content_row], {200: {
            "description": "架空の番組概要。灯台の明かりを頼りに、少女は古い観測日誌の手がかりを追う。"*10,
            "extended": ("◇今回の番組内容\n星を観測する最後の夜。\n"
                         "<script>window.epgScriptExecuted=true</script>\n◇出演者\n架空出演者\n"
                         "◇番組ホームページ\nhttps://example.com/promo"),
            "genre1":7,"subGenre1":0,
        }}, [], [], {})
        publish(db,report,rows,records,[])
    return eng


with TemporaryDirectory() as path:
    root=Path(path)
    engine=create(root)
    if '--state' in sys.argv:
        print(json.dumps(engine.snapshot(),ensure_ascii=False))
    else:
        app.state.management=(engine,Access('http://127.0.0.1:8080','fictional-browser-password'))
        uvicorn.run(app,host='127.0.0.1',port=8080,proxy_headers=False,access_log=False)
