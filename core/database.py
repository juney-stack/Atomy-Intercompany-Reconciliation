from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker, DeclarativeBase
from sqlalchemy.pool import StaticPool

from core.config import get_settings

settings = get_settings()

# Render 등 일부 호스팅은 "postgres://"로 연결 URL을 주는데, SQLAlchemy 1.4+는
# "postgresql://"만 인식한다 — 그대로 두면 배포 시 NoSuchModuleError로 부팅 실패.
_DATABASE_URL = settings.DATABASE_URL
if _DATABASE_URL.startswith("postgres://"):
    _DATABASE_URL = _DATABASE_URL.replace("postgres://", "postgresql://", 1)

if _DATABASE_URL.startswith("sqlite"):
    engine = create_engine(
        _DATABASE_URL,
        connect_args={"check_same_thread": False, "timeout": 30},
        poolclass=StaticPool,
    )
    # WAL 모드: 읽기/쓰기 동시성 개선 + 연결 끊김 방지
    @event.listens_for(engine, "connect")
    def _set_wal(dbapi_conn, _record):
        dbapi_conn.execute("PRAGMA journal_mode=WAL")
        dbapi_conn.execute("PRAGMA busy_timeout=10000")
else:
    engine = create_engine(
        _DATABASE_URL,
        pool_pre_ping=True,
        pool_recycle=3600,
    )
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


class Base(DeclarativeBase):
    pass


def init_db() -> None:
    """앱 시작 시 테이블 생성 + 최초 관리자 계정 초기화"""
    from models.models import User, Company  # 순환참조 방지 — 여기서 import
    Base.metadata.create_all(bind=engine)
    _migrate_tb_account_name()
    _migrate_coa_names()
    _migrate_hq_review()
    _migrate_coa_confirmation()
    _migrate_coa_confirmation_quarter()
    _migrate_period_quarter()
    _migrate_coa_account_type()
    _migrate_ic_entry_columns()
    _seed_admin()


def _migrate_ic_entry_columns() -> None:
    """ic_entries에 실제 업로드 양식(IT01/IT02) 기준 컬럼 추가 (기존 DB 호환)"""
    cols = [
        "txn_date DATE",
        "gl_name VARCHAR(200)",
        "local_currency VARCHAR(10)",
        "local_amount FLOAT",
        "upload_scope VARCHAR(10)",
    ]
    for col in cols:
        try:
            with engine.connect() as conn:
                conn.execute(text(f"ALTER TABLE ic_entries ADD COLUMN {col}"))
                conn.commit()
        except Exception:
            pass  # 이미 컬럼 존재


def _migrate_coa_account_type() -> None:
    """coa_items에 account_type 컬럼 추가 (기존 DB 호환)"""
    try:
        with engine.connect() as conn:
            conn.execute(text("ALTER TABLE coa_items ADD COLUMN account_type VARCHAR(30)"))
            conn.commit()
    except Exception:
        pass  # 이미 컬럼 존재


def _migrate_coa_confirmation_quarter() -> None:
    """coa_confirmations에 quarter 컬럼 추가 (기존 DB 호환) — 기존 행은 1분기로 채움"""
    try:
        with engine.connect() as conn:
            conn.execute(text("ALTER TABLE coa_confirmations ADD COLUMN quarter INTEGER DEFAULT 1"))
            conn.execute(text("UPDATE coa_confirmations SET quarter = 1 WHERE quarter IS NULL"))
            conn.commit()
    except Exception:
        pass  # 이미 컬럼 존재
    _migrate_coa_confirmation_unique_fix()


def _migrate_coa_confirmation_unique_fix() -> None:
    """coa_confirmations의 예전 UNIQUE(year) 제약을 UNIQUE(year, quarter)로 교체.

    quarter 컬럼을 나중에 ALTER TABLE로 추가하기 전, 최초 테이블은 year 단일 컬럼에
    UNIQUE가 걸려 있었다 — SQLite는 ALTER TABLE로 기존 제약을 바꿀 수 없으므로
    테이블을 재생성해서 옮겨야 한다. 이미 새 제약으로 되어 있으면 조용히 건너뛴다.
    """
    try:
        with engine.connect() as conn:
            row = conn.execute(text(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='coa_confirmations'"
            )).fetchone()
            if not row or not row[0]:
                return  # 테이블 없음 (다음 create_all에서 새로 생성됨)
            schema_sql = row[0].replace("\n", " ")
            if "UNIQUE (year, quarter)" in schema_sql or "UNIQUE(year, quarter)" in schema_sql:
                return  # 이미 새 스키마

            conn.execute(text("""
                CREATE TABLE coa_confirmations_new (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    year INTEGER NOT NULL,
                    quarter INTEGER NOT NULL DEFAULT 1,
                    fs01_count INTEGER DEFAULT 0,
                    fs02_count INTEGER DEFAULT 0,
                    confirmed_at DATETIME,
                    confirmed_by INTEGER,
                    UNIQUE (year, quarter)
                )
            """))
            conn.execute(text("""
                INSERT INTO coa_confirmations_new (id, year, quarter, fs01_count, fs02_count, confirmed_at, confirmed_by)
                SELECT id, year, COALESCE(quarter, 1), fs01_count, fs02_count, confirmed_at, confirmed_by
                FROM coa_confirmations
            """))
            conn.execute(text("DROP TABLE coa_confirmations"))
            conn.execute(text("ALTER TABLE coa_confirmations_new RENAME TO coa_confirmations"))
            conn.commit()
    except Exception:
        pass


def _migrate_period_quarter() -> None:
    """periods에 quarter 컬럼 추가 (기존 DB 호환) — 기존 행은 1분기로 채움"""
    try:
        with engine.connect() as conn:
            conn.execute(text("ALTER TABLE periods ADD COLUMN quarter INTEGER DEFAULT 1"))
            conn.execute(text("UPDATE periods SET quarter = 1 WHERE quarter IS NULL"))
            conn.commit()
    except Exception:
        pass  # 이미 컬럼 존재


def _migrate_tb_account_name() -> None:
    """tb_entries에 account_name 컬럼 추가 (기존 DB 호환)"""
    try:
        with engine.connect() as conn:
            conn.execute(text("ALTER TABLE tb_entries ADD COLUMN account_name VARCHAR(200)"))
            conn.commit()
    except Exception:
        pass  # 이미 컬럼 존재


def _migrate_coa_names() -> None:
    """coa_items에 name_ko, name_en 컬럼 추가 (기존 DB 호환)"""
    for col in ("name_ko VARCHAR(200)", "name_en VARCHAR(200)"):
        try:
            with engine.connect() as conn:
                conn.execute(text(f"ALTER TABLE coa_items ADD COLUMN {col}"))
                conn.commit()
        except Exception:
            pass


def _migrate_hq_review() -> None:
    """remarks에 hq_reviewed 컬럼 추가"""
    cols = [
        "hq_reviewed BOOLEAN DEFAULT 0",
        "hq_reviewed_by INTEGER",
        "hq_reviewed_at DATETIME",
    ]
    for col in cols:
        try:
            with engine.connect() as conn:
                conn.execute(text(f"ALTER TABLE remarks ADD COLUMN {col}"))
                conn.commit()
        except Exception:
            pass


def _migrate_coa_confirmation() -> None:
    """coa_confirmations 테이블 생성 (없으면)"""
    try:
        with engine.connect() as conn:
            conn.execute(text("""
                CREATE TABLE IF NOT EXISTS coa_confirmations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    year INTEGER UNIQUE NOT NULL,
                    fs01_count INTEGER DEFAULT 0,
                    fs02_count INTEGER DEFAULT 0,
                    confirmed_at DATETIME,
                    confirmed_by INTEGER
                )
            """))
            conn.commit()
    except Exception:
        pass


def _seed_admin() -> None:
    from models.models import User
    from core.auth import hash_password

    db = SessionLocal()
    try:
        if db.query(User).filter(User.role == "admin").first():
            return
        admin = User(
            email=settings.ADMIN_EMAIL,
            name=settings.ADMIN_NAME,
            password_hash=hash_password(settings.ADMIN_PASSWORD),
            role="admin",
            is_active=True,
        )
        db.add(admin)
        db.commit()
    finally:
        db.close()


