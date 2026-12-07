#!/usr/bin/env python3
"""KERIKO pilot: Python HTTP app backed by relational SQLite."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from http.cookies import SimpleCookie
from urllib.parse import urlparse, parse_qs
import json, os, secrets, sqlite3, hashlib, hmac, time, sys, getpass, re
from pathlib import Path
try:
    import bcrypt
except ImportError:
    bcrypt = None

ROOT = Path(__file__).parent
DB = Path(os.environ.get('BUSMAP_DB', ROOT / 'busmap.sqlite3'))

SCHEMA = '''
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS operators(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, kind TEXT NOT NULL DEFAULT 'Private', phone TEXT DEFAULT '', synthetic INTEGER NOT NULL DEFAULT 0 CHECK(synthetic IN (0,1)), name_ml TEXT DEFAULT '', active INTEGER NOT NULL DEFAULT 1, source TEXT DEFAULT '', verified INTEGER NOT NULL DEFAULT 0, last_verified TEXT DEFAULT '', updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS stops(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, area TEXT DEFAULT '', synthetic INTEGER NOT NULL DEFAULT 0 CHECK(synthetic IN (0,1)), name_ml TEXT DEFAULT '', transliterations TEXT DEFAULT '', latitude REAL, longitude REAL, source TEXT DEFAULT '', verified INTEGER NOT NULL DEFAULT 0, last_verified TEXT DEFAULT '', active INTEGER NOT NULL DEFAULT 1, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS routes(id INTEGER PRIMARY KEY, name TEXT NOT NULL, origin_id INTEGER NOT NULL REFERENCES stops(id), destination_id INTEGER NOT NULL REFERENCES stops(id), distance_km REAL CHECK(distance_km>=0), synthetic INTEGER NOT NULL DEFAULT 0 CHECK(synthetic IN (0,1)), name_ml TEXT DEFAULT '', active INTEGER NOT NULL DEFAULT 1, source TEXT DEFAULT '', verified INTEGER NOT NULL DEFAULT 0, last_verified TEXT DEFAULT '', updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS route_stops(route_id INTEGER NOT NULL REFERENCES routes(id) ON DELETE CASCADE, stop_id INTEGER NOT NULL REFERENCES stops(id), position INTEGER NOT NULL, PRIMARY KEY(route_id,position), UNIQUE(route_id,stop_id));
CREATE TABLE IF NOT EXISTS buses(id INTEGER PRIMARY KEY, registration TEXT NOT NULL UNIQUE, operator_id INTEGER NOT NULL REFERENCES operators(id), bus_type TEXT NOT NULL DEFAULT 'Ordinary', synthetic INTEGER NOT NULL DEFAULT 0 CHECK(synthetic IN (0,1)), route_id INTEGER REFERENCES routes(id), active INTEGER NOT NULL DEFAULT 1, name TEXT DEFAULT '', verified INTEGER NOT NULL DEFAULT 0, source TEXT DEFAULT '', last_verified TEXT DEFAULT '', updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS schedules(id INTEGER PRIMARY KEY, bus_id INTEGER NOT NULL REFERENCES buses(id) ON DELETE CASCADE, route_id INTEGER NOT NULL REFERENCES routes(id) ON DELETE CASCADE, departure TEXT NOT NULL, arrival TEXT NOT NULL, days TEXT NOT NULL DEFAULT 'Daily', active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)), synthetic INTEGER NOT NULL DEFAULT 0 CHECK(synthetic IN (0,1)), verified INTEGER NOT NULL DEFAULT 0, source TEXT DEFAULT '', last_verified TEXT DEFAULT '', valid_from TEXT DEFAULT '', valid_until TEXT DEFAULT '', updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS fares(id INTEGER PRIMARY KEY, route_id INTEGER NOT NULL REFERENCES routes(id) ON DELETE CASCADE, from_stop_id INTEGER NOT NULL REFERENCES stops(id), to_stop_id INTEGER NOT NULL REFERENCES stops(id), amount REAL NOT NULL CHECK(amount>=0), synthetic INTEGER NOT NULL DEFAULT 0 CHECK(synthetic IN (0,1)), verified INTEGER NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1, source TEXT DEFAULT '', valid_from TEXT DEFAULT '', valid_until TEXT DEFAULT '', last_verified TEXT DEFAULT '', updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS service_updates(id INTEGER PRIMARY KEY, title TEXT NOT NULL, message TEXT NOT NULL, level TEXT NOT NULL DEFAULT 'info', published TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)), synthetic INTEGER NOT NULL DEFAULT 0 CHECK(synthetic IN (0,1)), expires_at TEXT DEFAULT '', source TEXT DEFAULT '', title_ml TEXT DEFAULT '', message_ml TEXT DEFAULT '', updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS stop_times(id INTEGER PRIMARY KEY, schedule_id INTEGER NOT NULL REFERENCES schedules(id) ON DELETE CASCADE, stop_id INTEGER NOT NULL REFERENCES stops(id), stop_sequence INTEGER NOT NULL, arrival TEXT DEFAULT '', departure TEXT DEFAULT '', UNIQUE(schedule_id,stop_sequence));
CREATE TABLE IF NOT EXISTS administrators(id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL, salt TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS admin_sessions(token_hash TEXT PRIMARY KEY, csrf_token TEXT NOT NULL, expires_at INTEGER NOT NULL, created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS login_attempts(address TEXT PRIMARY KEY, count INTEGER NOT NULL DEFAULT 0, window_start INTEGER NOT NULL, blocked_until INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS administrative_audit_logs(id INTEGER PRIMARY KEY, username TEXT NOT NULL, action TEXT NOT NULL, entity TEXT NOT NULL, record_id INTEGER, details TEXT DEFAULT '', created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS idx_schedule_active_route ON schedules(active,route_id,departure);
CREATE INDEX IF NOT EXISTS idx_stop_times_schedule_sequence ON stop_times(schedule_id,stop_sequence);
CREATE INDEX IF NOT EXISTS idx_audit_created ON administrative_audit_logs(created_at);
'''

def connect():
    db=sqlite3.connect(DB); db.row_factory=sqlite3.Row; db.execute('PRAGMA foreign_keys=ON'); return db

MIGRATIONS = {
 'operators': {'name_ml':"TEXT DEFAULT ''", 'active':'INTEGER NOT NULL DEFAULT 1','source':"TEXT DEFAULT ''",'verified':'INTEGER NOT NULL DEFAULT 0','last_verified':"TEXT DEFAULT ''",'updated_at':"TEXT DEFAULT ''"},
 'stops': {'name_ml':"TEXT DEFAULT ''",'transliterations':"TEXT DEFAULT ''",'latitude':'REAL','longitude':'REAL','source':"TEXT DEFAULT ''",'verified':'INTEGER NOT NULL DEFAULT 0','last_verified':"TEXT DEFAULT ''",'active':'INTEGER NOT NULL DEFAULT 1','updated_at':"TEXT DEFAULT ''"},
 'routes': {'name_ml':"TEXT DEFAULT ''",'active':'INTEGER NOT NULL DEFAULT 1','source':"TEXT DEFAULT ''",'verified':'INTEGER NOT NULL DEFAULT 0','last_verified':"TEXT DEFAULT ''",'updated_at':"TEXT DEFAULT ''"},
 'buses': {'route_id':'INTEGER REFERENCES routes(id)','active':'INTEGER NOT NULL DEFAULT 1','name':"TEXT DEFAULT ''",'verified':'INTEGER NOT NULL DEFAULT 0','source':"TEXT DEFAULT ''",'last_verified':"TEXT DEFAULT ''",'updated_at':"TEXT DEFAULT ''"},
 'schedules': {'verified':'INTEGER NOT NULL DEFAULT 0','source':"TEXT DEFAULT ''",'last_verified':"TEXT DEFAULT ''",'valid_from':"TEXT DEFAULT ''",'valid_until':"TEXT DEFAULT ''",'updated_at':"TEXT DEFAULT ''"},
 'fares': {'verified':'INTEGER NOT NULL DEFAULT 0','active':'INTEGER NOT NULL DEFAULT 1','source':"TEXT DEFAULT ''",'valid_from':"TEXT DEFAULT ''",'valid_until':"TEXT DEFAULT ''",'last_verified':"TEXT DEFAULT ''",'updated_at':"TEXT DEFAULT ''"},
 'service_updates': {'expires_at':"TEXT DEFAULT ''",'source':"TEXT DEFAULT ''",'title_ml':"TEXT DEFAULT ''",'message_ml':"TEXT DEFAULT ''",'updated_at':"TEXT DEFAULT ''"}}

def init_db():
    db=connect(); db.executescript(SCHEMA)
    # Additive migrations keep the existing BUSMAP database and records intact.
    for table, columns in MIGRATIONS.items():
        existing={r['name'] for r in db.execute(f'PRAGMA table_info({table})')}
        for name, definition in columns.items():
            if name not in existing: db.execute(f'ALTER TABLE {table} ADD COLUMN {name} {definition}')
        if 'updated_at' in columns:db.execute(f"UPDATE {table} SET updated_at=CURRENT_TIMESTAMP WHERE updated_at='' OR updated_at IS NULL")
    db.executescript('''
      CREATE TRIGGER IF NOT EXISTS operators_updated AFTER UPDATE OF name,name_ml,kind,phone,active,source,verified,last_verified ON operators BEGIN UPDATE operators SET updated_at=CURRENT_TIMESTAMP WHERE id=NEW.id; END;
      CREATE TRIGGER IF NOT EXISTS stops_updated AFTER UPDATE OF name,name_ml,transliterations,area,latitude,longitude,active,source,verified,last_verified ON stops BEGIN UPDATE stops SET updated_at=CURRENT_TIMESTAMP WHERE id=NEW.id; END;
      CREATE TRIGGER IF NOT EXISTS routes_updated AFTER UPDATE OF name,name_ml,origin_id,destination_id,distance_km,active,source,verified,last_verified ON routes BEGIN UPDATE routes SET updated_at=CURRENT_TIMESTAMP WHERE id=NEW.id; END;
      CREATE TRIGGER IF NOT EXISTS buses_updated AFTER UPDATE OF registration,name,operator_id,route_id,bus_type,active,source,verified,last_verified ON buses BEGIN UPDATE buses SET updated_at=CURRENT_TIMESTAMP WHERE id=NEW.id; END;
      CREATE TRIGGER IF NOT EXISTS schedules_updated AFTER UPDATE OF bus_id,route_id,departure,arrival,days,active,valid_from,valid_until,source,verified,last_verified ON schedules BEGIN UPDATE schedules SET updated_at=CURRENT_TIMESTAMP WHERE id=NEW.id; END;
      CREATE TRIGGER IF NOT EXISTS fares_updated AFTER UPDATE OF route_id,from_stop_id,to_stop_id,amount,active,valid_from,valid_until,source,verified,last_verified ON fares BEGIN UPDATE fares SET updated_at=CURRENT_TIMESTAMP WHERE id=NEW.id; END;
      CREATE TRIGGER IF NOT EXISTS announcements_updated AFTER UPDATE OF title,title_ml,message,message_ml,level,published,expires_at,active,source ON service_updates BEGIN UPDATE service_updates SET updated_at=CURRENT_TIMESTAMP WHERE id=NEW.id; END;
    ''')
    if db.execute('SELECT count(*) FROM stops').fetchone()[0] == 0:
        ml_names={'Kasaragod':'കാസർഗോഡ്','Uppala':'ഉപ്പള','Kumbla':'കുമ്പള','Mangalpady':'മംഗൽപ്പാടി','Manjeshwar':'മഞ്ചേശ്വരം','Bekal':'ബേക്കൽ','Pallikkara':'പള്ളിക്കര','Kanhangad':'കാഞ്ഞങ്ങാട്'}
        for n in ['Kasaragod','Uppala','Kumbla','Mangalpady','Manjeshwar','Bekal','Pallikkara','Kanhangad']:
            db.execute('INSERT INTO stops(name,area,synthetic,name_ml,transliterations) VALUES(?,?,1,?,?)',(n,'Kasaragod district',ml_names[n],n))
        ids={r['name']:r['id'] for r in db.execute('SELECT id,name FROM stops')}
        db.execute("INSERT INTO operators(name,kind,synthetic) VALUES('Sample Operator','Private',1)")
        op=db.execute('SELECT id FROM operators').fetchone()[0]
        db.execute("INSERT INTO routes(name,origin_id,destination_id,distance_km,synthetic) VALUES('Kasaragod – Kanhangad',?,?,32,1)",(ids['Kasaragod'],ids['Kanhangad']))
        route=db.execute('SELECT id FROM routes').fetchone()[0]
        for i,n in enumerate(['Kasaragod','Kumbla','Bekal','Pallikkara','Kanhangad']): db.execute('INSERT INTO route_stops VALUES(?,?,?)',(route,ids[n],i))
        db.execute("INSERT INTO buses(registration,operator_id,bus_type,synthetic) VALUES('SAMPLE-01',?,'Ordinary',1)",(op,))
        bus=db.execute('SELECT id FROM buses').fetchone()[0]
        db.execute("INSERT INTO schedules(bus_id,route_id,departure,arrival,days,synthetic) VALUES(?,?, '08:00','09:10','Daily',1)",(bus,route))
        db.execute("INSERT INTO schedules(bus_id,route_id,departure,arrival,days,synthetic) VALUES(?,?, '10:30','11:40','Daily',1)",(bus,route))
        db.execute('INSERT INTO fares(route_id,from_stop_id,to_stop_id,amount,synthetic) VALUES(?,?,?,?,1)',(route,ids['Kasaragod'],ids['Kanhangad'],50))
        db.execute("INSERT INTO service_updates(title,message,level,synthetic) VALUES('Sample information only','These sample services are fictional and are not verified. Confirm timings locally before travelling.','info',1)")
    # Fill only blank Malayalam fields for these already-synthetic demo records.
    ml_names={'Kasaragod':'കാസർഗോഡ്','Uppala':'ഉപ്പള','Kumbla':'കുമ്പള','Mangalpady':'മംഗൽപ്പാടി','Manjeshwar':'മഞ്ചേശ്വരം','Bekal':'ബേക്കൽ','Pallikkara':'പള്ളിക്കര','Kanhangad':'കാഞ്ഞങ്ങാട്'}
    for english,malayalam in ml_names.items():
        db.execute("UPDATE stops SET name_ml=?,transliterations=CASE WHEN transliterations='' THEN ? ELSE transliterations END WHERE name=? AND synthetic=1 AND (name_ml IS NULL OR name_ml='')",(malayalam,english,english))
    db.execute("UPDATE routes SET name_ml='കാസർഗോഡ് – കാഞ്ഞങ്ങാട്' WHERE synthetic=1 AND name='Kasaragod – Kanhangad' AND (name_ml IS NULL OR name_ml='')")
    db.execute("UPDATE operators SET name_ml='മാതൃകാ ഓപ്പറേറ്റർ' WHERE synthetic=1 AND name='Sample Operator' AND (name_ml IS NULL OR name_ml='')")
    db.execute("UPDATE service_updates SET title_ml='മാതൃകാ വിവരം മാത്രം',message_ml='ഈ മാതൃകാ സർവീസുകൾ സാങ്കൽപ്പികവും സ്ഥിരീകരിക്കാത്തതുമാണ്. യാത്രയ്ക്ക് മുമ്പ് പ്രാദേശികമായി സമയം ഉറപ്പാക്കുക.' WHERE synthetic=1 AND title='Sample information only' AND (title_ml IS NULL OR title_ml='')")
    db.commit(); db.close()

TABLES = {
 'operators': ('operators', ['name','name_ml','kind','phone','active','source','verified','last_verified','synthetic']),
 'routes': ('routes', ['name','name_ml','origin_id','destination_id','distance_km','active','source','verified','last_verified','synthetic']),
 'stops': ('stops', ['name','name_ml','transliterations','area','latitude','longitude','active','source','verified','last_verified','synthetic']),
 'buses': ('buses', ['registration','name','operator_id','route_id','bus_type','active','source','verified','last_verified','synthetic']),
 'schedules': ('schedules', ['bus_id','route_id','departure','arrival','days','active','valid_from','valid_until','source','verified','last_verified','synthetic']),
 'fares': ('fares', ['route_id','from_stop_id','to_stop_id','amount','active','valid_from','valid_until','source','verified','last_verified','synthetic']),
 'updates': ('service_updates', ['title','title_ml','message','message_ml','level','published','expires_at','active','source','synthetic']),
 'stop-times': ('stop_times', ['schedule_id','stop_id','stop_sequence','arrival','departure'])}

def rows(sql, args=()):
    with connect() as db: return [dict(x) for x in db.execute(sql,args)]

def password_digest(password, salt=None):
    if bcrypt:
        if salt and isinstance(salt, bytes) and salt.startswith(b'$2'):
            return '', bcrypt.hashpw(password.encode(),salt).decode()
        return '', bcrypt.hashpw(password.encode(),bcrypt.gensalt(rounds=12)).decode()
    salt=salt or secrets.token_bytes(16)
    return salt.hex(), hashlib.scrypt(password.encode(),salt=salt,n=32768,r=8,p=1,dklen=64,maxmem=128*1024*1024).hex()

def create_admin_from_cli():
    init_db()
    with connect() as db:
        if db.execute('SELECT 1 FROM administrators LIMIT 1').fetchone():
            print('An administrator already exists. No changes made.'); return 1
    username=input('Administrator username: ').strip()
    password=getpass.getpass('New password (14–72 characters): ')
    if not username or not 14<=len(password.encode())<=72: print('Enter a username and a password between 14 and 72 bytes.'); return 1
    if password != getpass.getpass('Confirm password: '): print('Passwords do not match.'); return 1
    salt,digest=password_digest(password)
    with connect() as db: db.execute('INSERT INTO administrators(username,password_hash,salt) VALUES(?,?,?)',(username,digest,salt))
    print(f'Administrator {username!r} created.'); return 0

def token_digest(token): return hashlib.sha256(token.encode()).hexdigest()

def log_admin(db, username, action, entity, record_id=None, details=''):
    db.execute('INSERT INTO administrative_audit_logs(username,action,entity,record_id,details) VALUES(?,?,?,?,?)',(username,action,entity,record_id,details[:300]))

def search_services(origin='', destination='', journey_date=''):
    origin=origin.strip().lower(); destination=destination.strip().lower()
    valid_date=journey_date or time.strftime('%Y-%m-%d')
    sql='''SELECT sc.id schedule_id,sc.departure,sc.arrival,sc.days,sc.synthetic,sc.verified,sc.source,sc.valid_from,sc.valid_until,sc.updated_at schedule_updated_at,b.id bus_id,b.registration,b.name bus_name,b.bus_type,b.synthetic bus_synthetic,o.name operator,o.name_ml operator_ml,o.kind operator_kind,r.id route_id,r.name route_name,r.synthetic route_synthetic,r.distance_km,r.verified route_verified,
      os.name origin,os.name_ml origin_ml,ds.name destination,ds.name_ml destination_ml,
      (SELECT group_concat(x.label,' · ') FROM (SELECT st.name label FROM route_stops rs JOIN stops st ON st.id=rs.stop_id WHERE rs.route_id=r.id ORDER BY rs.position) x) stop_names,
              (SELECT group_concat(x.label,' · ') FROM (SELECT st.name_ml label FROM route_stops rs JOIN stops st ON st.id=rs.stop_id WHERE rs.route_id=r.id ORDER BY rs.position) x) stop_names_ml,
      (SELECT f.amount FROM fares f WHERE f.route_id=r.id AND f.from_stop_id=ors.stop_id AND f.to_stop_id=drs.stop_id AND f.active=1 AND f.verified=1 AND f.synthetic=0 AND (f.valid_from='' OR f.valid_from<=?) AND (f.valid_until='' OR f.valid_until>=?) LIMIT 1) fare
      FROM schedules sc JOIN buses b ON b.id=sc.bus_id JOIN operators o ON o.id=b.operator_id JOIN routes r ON r.id=sc.route_id
      JOIN stops os ON os.id=r.origin_id JOIN stops ds ON ds.id=r.destination_id JOIN route_stops ors ON ors.route_id=r.id JOIN stops ost ON ost.id=ors.stop_id JOIN route_stops drs ON drs.route_id=r.id JOIN stops dst ON dst.id=drs.stop_id
      WHERE sc.active=1 AND b.active=1 AND o.active=1 AND r.active=1 AND (sc.verified=1 OR sc.synthetic=1) AND (b.verified=1 OR b.synthetic=1) AND (o.verified=1 OR o.synthetic=1) AND (r.verified=1 OR r.synthetic=1) AND ors.position<drs.position
      AND (sc.valid_from='' OR sc.valid_from<=?) AND (sc.valid_until='' OR sc.valid_until>=?)'''
    vals=[valid_date,valid_date,valid_date,valid_date]
    if origin: sql+=" AND (lower(ost.name)=? OR lower(ost.name_ml)=? OR lower(ost.transliterations) LIKE ?)"; vals += [origin,origin,'%'+origin+'%']
    if destination: sql+=" AND (lower(dst.name)=? OR lower(dst.name_ml)=? OR lower(dst.transliterations) LIKE ?)"; vals += [destination,destination,'%'+destination+'%']
    return rows(sql+' GROUP BY sc.id ORDER BY sc.departure',vals)

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_): pass
    def send(self, data, status=200, mime='application/json; charset=utf-8', headers=None):
        b=data if isinstance(data,bytes) else (json.dumps(data,ensure_ascii=False).encode() if mime.startswith('application/json') else str(data).encode())
        self.send_response(status); self.send_header('Content-Type',mime); self.send_header('Content-Length',str(len(b)))
        self.send_header('X-Content-Type-Options','nosniff'); self.send_header('Referrer-Policy','strict-origin-when-cross-origin'); self.send_header('X-Frame-Options','DENY')
        for k,v in (headers or {}).items(): self.send_header(k,v)
        self.end_headers(); self.wfile.write(b)
    def body(self):
        n=int(self.headers.get('Content-Length','0'))
        if n>1_000_000: raise ValueError('Request is too large.')
        return json.loads(self.rfile.read(n) or b'{}')
    def session(self):
        c=SimpleCookie(self.headers.get('Cookie','')); cookie=c.get('keriko_session')
        if not cookie: return None
        now=int(time.time())
        with connect() as db:
            db.execute('DELETE FROM admin_sessions WHERE expires_at<?',(now,))
            row=db.execute('SELECT s.csrf_token,s.expires_at,a.username FROM admin_sessions s JOIN administrators a ON a.id=(SELECT id FROM administrators ORDER BY id LIMIT 1) WHERE s.token_hash=?',(token_digest(cookie.value),)).fetchone()
        return dict(row) if row and row['expires_at']>=now else None
    def is_admin(self): return self.session() is not None
    def csrf_ok(self, session):
        if not session or not hmac.compare_digest(str(self.headers.get('X-CSRF-Token','')),session['csrf_token']): return False
        origin=self.headers.get('Origin')
        if origin:
            scheme='https' if self.headers.get('X-Forwarded-Proto')=='https' else 'http'
            return origin==f'{scheme}://{self.headers.get("Host","")}'
        return True
    def page(self):
        self.send((ROOT/'index.html').read_bytes(),mime='text/html; charset=utf-8',headers={'Content-Security-Policy':"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'"})
    def do_GET(self):
        p=urlparse(self.path); path=p.path
        if path in ['/','/admin','/routes','/stops','/operators'] or path.startswith(('/bus/','/routes/','/stops/')): return self.page()
        if path in ['/app.js','/style.css','/manifest.webmanifest','/sw.js']:
            typ={'/app.js':'text/javascript','/style.css':'text/css','/manifest.webmanifest':'application/manifest+json','/sw.js':'text/javascript'}[path]
            return self.send((ROOT/path[1:]).read_bytes(),mime=typ+'; charset=utf-8')
        if path=='/api/session':
            s=self.session(); setup=not bool(rows('SELECT id FROM administrators LIMIT 1'))
            return self.send({'authenticated':bool(s),'csrf':s['csrf_token'] if s else None,'setup_required':setup})
        if path=='/api/meta': return self.send({'stops':rows('SELECT * FROM stops WHERE active=1 AND (verified=1 OR synthetic=1) ORDER BY name')})
        if path=='/api/stops': return self.send(rows('SELECT * FROM stops WHERE active=1 AND (verified=1 OR synthetic=1) ORDER BY name'))
        if path=='/api/operators': return self.send(rows('SELECT * FROM operators WHERE active=1 AND (verified=1 OR synthetic=1) ORDER BY name'))
        if path=='/api/routes':
            return self.send(rows('''SELECT r.*, a.name origin,a.name_ml origin_ml,z.name destination,z.name_ml destination_ml,
              (SELECT group_concat(st.name,' · ') FROM (SELECT s.name FROM route_stops rs JOIN stops s ON s.id=rs.stop_id WHERE rs.route_id=r.id ORDER BY rs.position) st) stop_names,
              (SELECT group_concat(st.name_ml,' · ') FROM (SELECT s.name_ml FROM route_stops rs JOIN stops s ON s.id=rs.stop_id WHERE rs.route_id=r.id ORDER BY rs.position) st) stop_names_ml
              FROM routes r JOIN stops a ON a.id=r.origin_id JOIN stops z ON z.id=r.destination_id WHERE r.active=1 AND (r.verified=1 OR r.synthetic=1) ORDER BY r.name'''))
        if path=='/api/updates': return self.send(rows("SELECT * FROM service_updates WHERE active=1 AND (expires_at='' OR expires_at>=date('now')) ORDER BY published DESC"))
        if path.startswith('/api/route/'):
            rid=path.rsplit('/',1)[-1]
            if not rid.isdigit():return self.send({'error':'Not found'},404)
            item=rows('SELECT r.*,a.name origin,a.name_ml origin_ml,z.name destination,z.name_ml destination_ml FROM routes r JOIN stops a ON a.id=r.origin_id JOIN stops z ON z.id=r.destination_id WHERE r.id=? AND r.active=1 AND (r.verified=1 OR r.synthetic=1)',(rid,))
            if not item:return self.send({'error':'Route not found'},404)
            item=item[0]
            item['stops']=rows('SELECT s.id,s.name,s.name_ml,s.verified,rs.position FROM route_stops rs JOIN stops s ON s.id=rs.stop_id WHERE rs.route_id=? AND s.active=1 AND (s.verified=1 OR s.synthetic=1) ORDER BY rs.position',(rid,))
            item['services']=rows('''SELECT sc.id schedule_id,b.id bus_id,b.name bus_name,b.registration,o.name operator,sc.departure,sc.arrival,sc.days,sc.verified,sc.synthetic FROM schedules sc JOIN buses b ON b.id=sc.bus_id JOIN operators o ON o.id=b.operator_id WHERE sc.route_id=? AND sc.active=1 AND b.active=1 AND o.active=1 AND (sc.verified=1 OR sc.synthetic=1) AND (b.verified=1 OR b.synthetic=1) AND (o.verified=1 OR o.synthetic=1) ORDER BY sc.departure''',(rid,))
            return self.send(item)
        if path.startswith('/api/stop/'):
            sid=path.rsplit('/',1)[-1]
            if not sid.isdigit():return self.send({'error':'Not found'},404)
            item=rows('SELECT * FROM stops WHERE id=? AND active=1 AND (verified=1 OR synthetic=1)',(sid,))
            if not item:return self.send({'error':'Stop not found'},404)
            item=item[0];item['routes']=rows('''SELECT r.*,a.name origin,a.name_ml origin_ml,z.name destination,z.name_ml destination_ml FROM route_stops rs JOIN routes r ON r.id=rs.route_id JOIN stops a ON a.id=r.origin_id JOIN stops z ON z.id=r.destination_id WHERE rs.stop_id=? AND r.active=1''',(sid,))
            return self.send(item)
        if path=='/api/search':
            q=parse_qs(p.query); origin=q.get('from',[''])[0].strip().lower(); dest=q.get('to',[''])[0].strip().lower(); journey_date=q.get('date',[''])[0]
            return self.send(search_services(origin,dest,journey_date))
        if path.startswith('/api/bus/'):
            bid=path.rsplit('/',1)[-1]
            if not bid.isdigit(): return self.send({'error':'Not found'},404)
            selected_schedule=parse_qs(p.query).get('schedule',[''])[0]
            schedule_filter=' AND sc.id=?' if selected_schedule.isdigit() else ''
            args=(bid,selected_schedule) if schedule_filter else (bid,)
            items=rows('''SELECT b.*,o.name operator,o.name_ml operator_ml,sc.id schedule_id,sc.departure,sc.arrival,sc.days,sc.verified,sc.synthetic schedule_synthetic,sc.source,sc.valid_from,sc.valid_until,sc.last_verified schedule_last_verified,sc.updated_at schedule_updated_at,r.id route_id,r.name route_name,r.name_ml route_name_ml,r.distance_km,os.name origin,os.name_ml origin_ml,ds.name destination,ds.name_ml destination_ml,
              (SELECT group_concat(st.name,' · ') FROM (SELECT s.name FROM route_stops rs JOIN stops s ON s.id=rs.stop_id WHERE rs.route_id=r.id ORDER BY rs.position) st) stop_names,
              (SELECT amount FROM fares f WHERE f.route_id=r.id AND f.from_stop_id=r.origin_id AND f.to_stop_id=r.destination_id AND f.verified=1 AND f.synthetic=0 AND f.active=1 LIMIT 1) fare
              FROM buses b JOIN operators o ON o.id=b.operator_id JOIN schedules sc ON sc.bus_id=b.id JOIN routes r ON r.id=sc.route_id JOIN stops os ON os.id=r.origin_id JOIN stops ds ON ds.id=r.destination_id WHERE b.id=? AND b.active=1 AND sc.active=1 AND r.active=1 AND o.active=1 AND (sc.verified=1 OR sc.synthetic=1) AND (b.verified=1 OR b.synthetic=1) AND (o.verified=1 OR o.synthetic=1) AND (r.verified=1 OR r.synthetic=1)'''+schedule_filter+' ORDER BY sc.departure',args)
            for item in items:item['stop_times']=rows('SELECT st.stop_sequence,st.arrival,st.departure,s.name,s.name_ml FROM stop_times st JOIN stops s ON s.id=st.stop_id WHERE st.schedule_id=? ORDER BY st.stop_sequence',(item['schedule_id'],))
            return self.send(items)
        if path.startswith('/api/admin/'):
            session=self.session()
            if not session:return self.send({'error':'Authentication required'},401)
            key=path.rsplit('/',1)[-1]
            if key=='dashboard':
                return self.send({t:rows(f'SELECT count(*) count FROM {t}')[0]['count'] for t in ['buses','operators','routes','stops','schedules']} | {'unverified_schedules':rows('SELECT count(*) count FROM schedules WHERE verified=0')[0]['count'],'recent':rows('SELECT * FROM administrative_audit_logs ORDER BY id DESC LIMIT 8')})
            if key=='audit':return self.send(rows('SELECT * FROM administrative_audit_logs ORDER BY id DESC LIMIT 100'))
            if key=='route-stops':
                route_id=parse_qs(p.query).get('route_id',[''])[0]
                return self.send(rows('SELECT rs.route_id,rs.stop_id,rs.position,s.name,s.name_ml FROM route_stops rs JOIN stops s ON s.id=rs.stop_id WHERE rs.route_id=? ORDER BY rs.position',(route_id,)))
            if key not in TABLES:return self.send({'error':'Not found'},404)
            table,_=TABLES[key]; return self.send(rows(f'SELECT * FROM {table} ORDER BY id DESC'))
        return self.send({'error':'Not found'},404)
    def do_POST(self):
        p=urlparse(self.path)
        try: data=self.body()
        except (ValueError,json.JSONDecodeError): return self.send({'error':'Invalid request body.'},400)
        if not isinstance(data,dict):return self.send({'error':'JSON object expected.'},400)
        if p.path=='/api/login':
            address=self.client_address[0]; now=int(time.time())
            origin=self.headers.get('Origin')
            if origin:
                scheme='https' if self.headers.get('X-Forwarded-Proto')=='https' else 'http'
                if origin!=f'{scheme}://{self.headers.get("Host","")}':return self.send({'error':'Invalid request origin.'},403)
            with connect() as db:
                attempt=db.execute('SELECT * FROM login_attempts WHERE address=?',(address,)).fetchone()
                if attempt and attempt['blocked_until']>now:return self.send({'error':'Too many attempts. Try again later.'},429)
                admin=db.execute('SELECT * FROM administrators WHERE username=?',(str(data.get('username','')),)).fetchone()
                valid=False
                if admin:
                    if admin['password_hash'].startswith('$2'):
                        password=str(data.get('password',''))
                        valid=bool(bcrypt and len(password.encode())<=72 and bcrypt.checkpw(password.encode(),admin['password_hash'].encode()))
                    else:
                        _,digest=password_digest(str(data.get('password','')),bytes.fromhex(admin['salt']))
                        valid=hmac.compare_digest(digest,admin['password_hash'])
                if not valid:
                    count=(attempt['count']+1 if attempt and now-attempt['window_start']<900 else 1); start=attempt['window_start'] if attempt and now-attempt['window_start']<900 else now
                    db.execute('INSERT OR REPLACE INTO login_attempts(address,count,window_start,blocked_until) VALUES(?,?,?,?)',(address,count,start,now+900 if count>=5 else 0))
                    return self.send({'error':'Incorrect username or password.'},401)
                db.execute('DELETE FROM login_attempts WHERE address=?',(address,)); token=secrets.token_urlsafe(40); csrf=secrets.token_urlsafe(32); expiry=now+28800
                db.execute('INSERT INTO admin_sessions(token_hash,csrf_token,expires_at,created_at) VALUES(?,?,?,?)',(token_digest(token),csrf,expiry,now)); log_admin(db,admin['username'],'login','session')
            secure='; Secure' if self.headers.get('X-Forwarded-Proto')=='https' else ''
            return self.send({'ok':True,'csrf':csrf},headers={'Set-Cookie':f'keriko_session={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age=28800{secure}'})
        session=self.session()
        if p.path=='/api/logout':
            if not self.csrf_ok(session):return self.send({'error':'Invalid session token.'},403)
            with connect() as db: db.execute('DELETE FROM admin_sessions WHERE token_hash=?',(token_digest(SimpleCookie(self.headers.get('Cookie',''))['keriko_session'].value),)); log_admin(db,session['username'],'logout','session')
            return self.send({'ok':True},headers={'Set-Cookie':'keriko_session=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0'})
        if p.path.startswith('/api/admin/'):
            if not session:return self.send({'error':'Authentication required'},401)
            if not self.csrf_ok(session):return self.send({'error':'Invalid session token.'},403)
            key=p.path.rsplit('/',1)[-1]
            if key=='route-stops':
                route_id=data.get('route_id'); stops=data.get('stop_ids')
                if not isinstance(stops,list) or not route_id:return self.send({'error':'Route and ordered stops are required.'},400)
                try:
                    with connect() as db:
                        route=db.execute('SELECT origin_id,destination_id FROM routes WHERE id=?',(route_id,)).fetchone()
                        if not route:return self.send({'error':'Route not found.'},404)
                        if not stops or stops[0]!=route['origin_id'] or stops[-1]!=route['destination_id']:return self.send({'error':'The first and last stops must match this route’s origin and destination.'},400)
                        db.execute('DELETE FROM route_stops WHERE route_id=?',(route_id,))
                        for position,stop_id in enumerate(stops):db.execute('INSERT INTO route_stops(route_id,stop_id,position) VALUES(?,?,?)',(route_id,stop_id,position))
                        log_admin(db,session['username'],'reorder','route_stops',route_id,','.join(map(str,stops)))
                    return self.send({'ok':True})
                except sqlite3.Error:return self.send({'error':'Check route and stop IDs. Duplicate stops are not allowed.'},400)
            if key not in TABLES:return self.send({'error':'Not found'},404)
            table,fields=TABLES[key]; present=[f for f in fields if f in data]
            try:
                if not present: raise ValueError('Provide at least one field.')
                required={'operators':['name'],'routes':['name','origin_id','destination_id'],'stops':['name'],'buses':['registration','operator_id'],'schedules':['bus_id','route_id','departure'],'fares':['route_id','from_stop_id','to_stop_id','amount'],'updates':['title','message'],'stop-times':['schedule_id','stop_id','stop_sequence']}[key]
                if not data.get('id') and any(not str(data.get(k,'')).strip() for k in required):raise ValueError('Required fields are missing.')
                if key=='schedules':
                    if 'arrival' not in data and not data.get('id'):data['arrival']='';present.append('arrival')
                    for field in ['departure','arrival']:
                        if field in data and data[field]:
                            m=re.fullmatch(r'(\d{2}):(\d{2})',str(data[field]))
                            if not m or int(m.group(1))>23 or int(m.group(2))>59:raise ValueError('Times must use 24-hour HH:MM format.')
                    if not data.get('id'):
                        with connect() as db:
                            duplicate=db.execute('SELECT 1 FROM schedules WHERE bus_id=? AND route_id=? AND departure=? AND days=? AND valid_from=? AND active=1',(data.get('bus_id'),data.get('route_id'),data.get('departure'),data.get('days','Daily'),data.get('valid_from',''))).fetchone()
                        if duplicate:raise ValueError('An active schedule already has this bus, route, departure, days and validity start.')
                for field in ['valid_from','valid_until','last_verified']:
                    if data.get(field):
                        try:time.strptime(str(data[field]),'%Y-%m-%d')
                        except ValueError:raise ValueError(f'{field} must use YYYY-MM-DD format.')
                if key=='stops' and ('latitude' in data or 'longitude' in data):
                    lat,lon=data.get('latitude'),data.get('longitude')
                    if lat is not None and not -90<=float(lat)<=90 or lon is not None and not -180<=float(lon)<=180:raise ValueError('Coordinates are outside valid ranges.')
                if key in {'operators','routes','stops','buses','schedules','fares'} and data.get('verified'):
                    if not str(data.get('source','')).strip() or not str(data.get('last_verified','')).strip():raise ValueError('Verified records need a source and last-verified date.')
                with connect() as db:
                    if data.get('id'):
                        vals=[data[k] for k in present]+[data['id']]; db.execute(f"UPDATE {table} SET "+','.join(f'{k}=?' for k in present)+' WHERE id=?',vals); ident=data['id']; action='update'
                    else:
                        db.execute(f"INSERT INTO {table} ({','.join(present)}) VALUES ({','.join('?' for _ in present)})",[data[k] for k in present]); ident=db.execute('SELECT last_insert_rowid()').fetchone()[0]; action='create'
                    log_admin(db,session['username'],action,key,ident)
                return self.send({'ok':True,'id':ident},201)
            except (sqlite3.Error,ValueError,TypeError) as e:return self.send({'error':str(e) if isinstance(e,ValueError) else 'Check required fields and linked records.'},400)
        return self.send({'error':'Not found'},404)
    def do_DELETE(self):
        session=self.session()
        if not session:return self.send({'error':'Authentication required'},401)
        if not self.csrf_ok(session):return self.send({'error':'Invalid session token.'},403)
        p=urlparse(self.path); parts=p.path.split('/')
        if len(parts)!=5 or parts[2]!='admin' or parts[3] not in TABLES:return self.send({'error':'Not found'},404)
        key=parts[3];table,_=TABLES[key]
        try:
            with connect() as db:db.execute(f'DELETE FROM {table} WHERE id=?',(parts[4],));log_admin(db,session['username'],'delete',key,int(parts[4]))
            return self.send({'ok':True})
        except sqlite3.Error:return self.send({'error':'This record is still in use. Deactivate it instead.'},409)

if __name__=='__main__':
    if len(sys.argv)>1 and sys.argv[1]=='--create-admin':raise SystemExit(create_admin_from_cli())
    init_db(); port=int(os.environ.get('PORT','8000')); host=os.environ.get('HOST','127.0.0.1'); print(f'KERIKO available at http://{host}:{port}'); ThreadingHTTPServer((host,port),Handler).serve_forever()
