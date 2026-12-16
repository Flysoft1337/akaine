import json
import shutil
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from urllib.request import urlopen

DB = Path("/var/lib/arclight-monitor/history.db")
LOGS = Path("/var/log/caddy")


def report(traffic=False):
    if not DB.is_file():
        return []
    with closing(sqlite3.connect(DB.as_uri()+"?mode=ro", uri=True)) as db:
        today = int(time.time()+28800)//86400
        if traffic:
            return db.execute("""SELECT date(day*86400,'unixepoch'),song,bundle,apk,api,web
                FROM traffic WHERE day>=? ORDER BY day DESC""",(today-6,)).fetchall()
        return db.execute("""SELECT date(ts,'unixepoch','+8 hours'),count(*),sum(api),sum(charts),
              sum(link),sum(maintenance),max(ts) FROM samples WHERE ts>=?
              GROUP BY 1 ORDER BY 1 DESC""", ((today-6)*86400-28800,)).fetchall()


def read_api(path):
    try:
        with urlopen("http://127.0.0.1:18080/portal/api/"+path,timeout=5) as r:
            return json.load(r)
    except (OSError,ValueError):
        return {}


def collect(db, path):
    with path.open("rb") as f:
        stat = path.stat()
        key = str(stat.st_ino)
        row = db.execute("SELECT pos FROM offsets WHERE inode=?", (key,)).fetchone()
        if row and row[0]<=stat.st_size:
            f.seek(row[0])
        totals = {}
        while True:
            pos = f.tell()
            line = f.readline()
            if not line.endswith(b"\n"):
                break
            try:
                event = json.loads(line)
                uri = event["request"]["uri"]
                day = int(event["ts"]+28800)//86400
                column = {"/download/":0,"/bundle/":1,"/app/":2}.get(uri,4 if "web" in path.name else 3)
                totals.setdefault(day,[0]*5)[column] += event["size"]
            except (ValueError,KeyError,TypeError):
                continue
        for day, sizes in totals.items():
            db.execute("""INSERT INTO traffic VALUES(?,?,?,?,?,?) ON CONFLICT(day) DO UPDATE SET
              song=song+excluded.song,bundle=bundle+excluded.bundle,apk=apk+excluded.apk,
              api=api+excluded.api,web=web+excluded.web""",(day,*sizes))
        db.execute("INSERT OR REPLACE INTO offsets VALUES(?,?,?)",(key,pos,int(stat.st_mtime)))


def capture_resources(db, now):
    cpu = list(map(int, Path("/proc/stat").read_text().splitlines()[0].split()[1:9]))
    total, idle = sum(cpu), cpu[3]+cpu[4]
    previous = db.execute("SELECT ts,total,idle FROM resources ORDER BY ts DESC LIMIT 1").fetchone()
    busy = None
    if previous and now-previous[0] < 120 and total > previous[1] and idle >= previous[2]:
        busy = 100*(1-(idle-previous[2])/(total-previous[1]))
    mem = {k:int(v) for k,v,*_ in (row.split() for row in Path("/proc/meminfo").read_text().splitlines())}
    disk = shutil.disk_usage("/srv")
    db.execute("INSERT OR REPLACE INTO resources VALUES(?,?,?,?,?,?)",
               (now,total,idle,busy,100*(1-mem["MemAvailable:"]/mem["MemTotal:"]),100*disk.used/disk.total))
    db.execute("DELETE FROM resources WHERE ts<?",(now-8*86400,))


def resource_history(hours):
    now = int(time.time())
    start = now-hours*3600
    step = {1:60,24:300,168:3600}[hours]
    if not DB.is_file():
        return []
    with closing(sqlite3.connect(DB.as_uri()+"?mode=ro",uri=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='resources'").fetchone():
            return []
        rows = db.execute("""SELECT ts/? AS bucket,avg(cpu),avg(memory),avg(disk)
            FROM resources WHERE ts BETWEEN ? AND ? GROUP BY bucket ORDER BY bucket""",
            (step,start,now)).fetchall()
    charts = []
    for col, label in enumerate(("CPU","内存","系统盘"),1):
        series, values = [], []
        previous = None
        for row in rows:
            value = row[col]
            if value is None:
                continue
            bucket = row[0]
            if previous is None or bucket != previous+1:
                series.append([])
            x = (bucket-start//step)*600/(hours*3600//step)
            series[-1].append(f"{x:.1f},{100-value:.2f}")
            previous = bucket
            values.append(value)
        if values:
            charts.append(dict(name=label,latest=values[-1],peak=max(values),
                               stamp=time.strftime("%m-%d %H:%M",time.gmtime(previous*step+28800)),
                               segments=[" ".join(s) for s in series]))
    return charts


def sample():
    now = int(time.time())
    api = read_api("health")
    link = read_api("linkplay/rooms")
    with closing(sqlite3.connect(DB)) as db, db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS resources(ts INTEGER PRIMARY KEY,total,idle,cpu,memory,disk);
        CREATE TABLE IF NOT EXISTS samples(ts INTEGER PRIMARY KEY,api,charts,link,maintenance);
        CREATE TABLE IF NOT EXISTS traffic(day INTEGER PRIMARY KEY,song,bundle,apk,api,web);
        CREATE TABLE IF NOT EXISTS offsets(inode TEXT PRIMARY KEY,pos,modified);
        """)
        db.execute("INSERT OR REPLACE INTO samples VALUES(?,?,?,?,?)",(now,"database" in api,
                   bool(api.get("database")),link.get("status")=="online",bool(api.get("maintenance"))))
        capture_resources(db,now)
        for path in LOGS.glob("arclight-*.log"):
            collect(db,path)
        db.execute("DELETE FROM samples WHERE ts<?",(now-8*86400,))
        db.execute("DELETE FROM traffic WHERE day<?",(now//86400-8,))
        db.execute("DELETE FROM offsets WHERE modified<?",(now-10*86400,))


if __name__ == "__main__":
    sample()
