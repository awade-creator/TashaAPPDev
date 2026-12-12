import os
import psycopg2
from psycopg2.pool import SimpleConnectionPool


def normalize_database_url(url):
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql://", 1)
    return url


DATABASE_URL = os.environ.get("DATABASE_URL")
if not DATABASE_URL:
    raise RuntimeError("DATABASE_URL is not set")

DATABASE_URL = normalize_database_url(DATABASE_URL)

pool = SimpleConnectionPool(
    1,
    10,
    DATABASE_URL,
    sslmode="require"
)


def get_conn():
    return pool.getconn()


def release_conn(conn):
    pool.putconn(conn)


def init_db():
    conn = get_conn()
    try:
        cur = conn.cursor()

        cur.execute("""
        CREATE TABLE IF NOT EXISTS phase1_visits (
            id SERIAL PRIMARY KEY,
            ip TEXT UNIQUE NOT NULL,
            race TEXT NOT NULL,
            lat DOUBLE PRECISION,
            lon DOUBLE PRECISION,
            city TEXT,
            region TEXT,
            country TEXT,
            created_at TIMESTAMPTZ DEFAULT NOW()
        );
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS chains (
            id SERIAL PRIMARY KEY,
            chain_id TEXT UNIQUE NOT NULL,
            creator_device_id TEXT NOT NULL,
            created_at TIMESTAMPTZ DEFAULT NOW()
        );
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS chain_steps (
            id SERIAL PRIMARY KEY,
            chain_id TEXT NOT NULL,
            step INTEGER NOT NULL,
            device_id TEXT NOT NULL,
            ip TEXT,
            race TEXT NOT NULL,
            category VARCHAR(100),
            lat DOUBLE PRECISION,
            lon DOUBLE PRECISION,
            city TEXT,
            region TEXT,
            country TEXT,
            created_at TIMESTAMPTZ DEFAULT NOW(),
            CONSTRAINT unique_chain_step UNIQUE (chain_id, step),
            CONSTRAINT unique_chain_device UNIQUE (chain_id, device_id)
        );
        """)

        cur.execute("ALTER TABLE chain_steps ADD COLUMN IF NOT EXISTS category VARCHAR(100)")

        cur.execute("""
        CREATE TABLE IF NOT EXISTS contact_messages (
            id SERIAL PRIMARY KEY,
            created_at TIMESTAMPTZ DEFAULT NOW(),
            name TEXT NOT NULL,
            email TEXT NOT NULL,
            subject TEXT,
            message TEXT NOT NULL,
            ip TEXT
        );
        """)

        conn.commit()
        cur.close()
    finally:
        release_conn(conn)
