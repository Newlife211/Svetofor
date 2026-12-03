"""Одноразовый импорт данных со старого сервера в базу Светофора (запускается сервисом import)."""
import gzip, hashlib, os, sys, time
import psycopg2
from cryptography.fernet import Fernet

blob = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "import.sql.gz.enc"), "rb").read()
data = Fernet(os.environ["IMPORT_KEY"].encode()).decrypt(blob)
digest = hashlib.sha256(data).hexdigest()[:16]
sql = gzip.decompress(data).decode("utf-8")

for _ in range(100):  # ждём, пока бот создаст таблицы миграциями
    try:
        conn = psycopg2.connect(os.environ["DATABASE_URL"])
        conn.autocommit = True
        cur = conn.cursor()
        cur.execute("SELECT to_regclass('public.runs') IS NOT NULL")
        if cur.fetchone()[0]:
            break
        conn.close()
    except psycopg2.OperationalError:
        pass
    time.sleep(3)
else:
    sys.exit("IMPORT_FAILED: таблицы не появились")

cur.execute("SELECT value FROM settings WHERE key = 'import_done'")
row = cur.fetchone()
if row and row[0] == digest:
    print(f"IMPORT_SKIPPED: импорт {digest} уже выполнен")
    sys.exit(0)

cur.execute(sql)
cur.execute("INSERT INTO settings (key, value) VALUES ('import_done', %s) "
            "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", (digest,))
cur.execute("SELECT (SELECT count(*) FROM companies), (SELECT count(*) FROM checks)")
print("IMPORT_OK %s: компаний %s, проверок %s" % ((digest,) + cur.fetchone()))
