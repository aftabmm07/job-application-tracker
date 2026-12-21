"""Explicit targets and read-only verification before adopting a legacy database."""
import os
import re
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import Date, DateTime, Integer, String, Text, inspect, text
from sqlalchemy.engine import URL
from sqlalchemy.exc import CompileError

from app.database_config import (
    DEMO_HOST, DEMO_PORT, DEMO_USER, DatabaseConfigurationError,
    demo_database_target, runtime_database_mode, stack_database_target,
    validate_database_name,
)

BASELINE = "0001_legacy"
STACK_TABLES_BY_REVISION = {
    None: frozenset(),
    "0001_legacy": frozenset({"job_applications"}),
    "0002_auth_models": frozenset({"job_applications", "users", "sessions"}),
    "0003_email_verification_tokens": frozenset({
        "job_applications", "users", "sessions", "email_verification_tokens"}),
    "0004_email_verification_outbox": frozenset({
        "job_applications", "users", "sessions", "email_verification_tokens",
        "email_verification_outbox"}),
    "0005_user_profile": frozenset({
        "job_applications", "users", "sessions", "email_verification_tokens",
        "email_verification_outbox"}),
    "0006_ai_budget_ledger": frozenset({
        "job_applications", "users", "sessions", "email_verification_tokens",
        "email_verification_outbox", "ai_budget_control", "ai_budget_months",
        "ai_budget_attempts"}),
}


def _baseline_type_matches(actual, expected, dialect):
    """Compare SQL meaning, accepting dialect aliases but not wider subclasses."""
    try:
        actual_sql = str(actual.compile(dialect=dialect)).upper()
        expected_sql = str(expected.compile(dialect=dialect)).upper()
    except CompileError:
        return False
    # PostgreSQL's implicit timestamp precision is six fractional digits.
    if dialect.name == "postgresql" and getattr(actual, "precision", None) == 6:
        actual_sql = actual_sql.replace("TIMESTAMP(6)", "TIMESTAMP", 1)
    return actual_sql == expected_sql


def migration_url():
    if os.environ.get("APP_DATABASE_MODE") == "stack":
        target = stack_database_target(os.environ)
        if os.environ.get("MIGRATION_DATABASE_NAME") != target.name:
            raise RuntimeError("MIGRATION_DATABASE_NAME must match the selected stack run")
        return URL.create("postgresql+psycopg", username=target.user, password=target.password,
                          host=target.host, port=target.port, database=target.name)
    if os.environ.get("APP_DATABASE_MODE") == "demo":
        target = demo_database_target(os.environ)
        if os.environ.get("MIGRATION_DATABASE_NAME") != target.name:
            raise RuntimeError("MIGRATION_DATABASE_NAME must match the selected demo run")
        return URL.create("postgresql+psycopg", username=DEMO_USER, password=target.password,
                          host=DEMO_HOST, port=DEMO_PORT, database=target.name)
    load_dotenv(Path(__file__).resolve().parents[2] / ".env", override=False)
    # Keep the existing disposable mode blocked and reject unexpected modes.
    if runtime_database_mode(os.environ) != "ordinary":
        raise RuntimeError("Migration mode is unavailable")
    try:
        name = validate_database_name(os.getenv("MIGRATION_DATABASE_NAME"), "MIGRATION_DATABASE_NAME")
    except DatabaseConfigurationError:
        raise RuntimeError("An explicit non-original valid MIGRATION_DATABASE_NAME is required") from None
    password = os.getenv("POSTGRES_PASSWORD")
    if not password:
        raise RuntimeError("POSTGRES_PASSWORD is required")
    return URL.create(
        "postgresql+psycopg", username=os.getenv("MIGRATION_DATABASE_USER", "jobtracker"),
        password=password, host=os.getenv("MIGRATION_DATABASE_HOST", "127.0.0.1"),
        port=int(os.getenv("MIGRATION_DATABASE_PORT", "5432")), database=name,
    )


def check_target(connection, expected_name=None):
    if connection.dialect.name == "postgresql":
        try:
            validate_database_name(expected_name, "MIGRATION_DATABASE_NAME")
        except DatabaseConfigurationError:
            raise RuntimeError("Explicit non-original valid PostgreSQL target required") from None
        actual = connection.scalar(text("SELECT current_database()"))
        try:
            validate_database_name(actual, "PostgreSQL database identity")
        except DatabaseConfigurationError:
            raise RuntimeError("PostgreSQL migration target is invalid or forbidden") from None
        if actual != expected_name:
            raise RuntimeError("PostgreSQL migration target does not match the approved database")
        if connection.scalar(text("SELECT current_schema()")) != "public":
            raise RuntimeError("Migration rehearsal requires the public schema")
    elif connection.dialect.name != "sqlite":
        raise RuntimeError("Only PostgreSQL and SQLite migration targets are supported")


def check_stack_target(connection, target):
    """Validate a supplied stack connection and its pre-migration state."""
    url = connection.engine.url
    if (connection.dialect.name != "postgresql"
            or (url.drivername, url.host, url.port, url.username, url.database) !=
            ("postgresql+psycopg", target.host, target.port, target.user, target.name)
            or url.password != target.password or url.query):
        raise RuntimeError("Stack migration connection does not match the selected target")
    check_target(connection, target.name)
    if (connection.scalar(text("SELECT current_user")) != target.user
            or connection.scalar(text("SELECT inet_server_port()")) != target.port):
        raise RuntimeError("Stack migration server identity does not match the selected run")
    inspector = inspect(connection)
    tables = set(inspector.get_table_names(schema="public"))
    if inspector.get_view_names(schema="public") or inspector.get_materialized_view_names(schema="public"):
        raise RuntimeError("Stack migration schema contains unexpected views")
    if "alembic_version" in tables:
        revisions = connection.scalars(text("SELECT version_num FROM public.alembic_version")).all()
        if len(revisions) != 1 or revisions[0] not in STACK_TABLES_BY_REVISION or revisions[0] is None:
            raise RuntimeError("Stack migration revision is missing or unexpected")
        revision = revisions[0]
    else:
        revision = None
    if tables - {"alembic_version"} != STACK_TABLES_BY_REVISION[revision]:
        raise RuntimeError("Stack migration schema does not match its revision")


def verify_legacy_schema(connection):
    """Fail closed on schema drift. This function never stamps or changes records."""
    inspector = inspect(connection)
    tables = set(inspector.get_table_names()) - {"alembic_version"}
    if (tables != {"job_applications"} or inspector.get_view_names()
            or (connection.dialect.name == "postgresql" and inspector.get_materialized_view_names())):
        raise RuntimeError("Legacy schema must contain only the expected application table")
    columns = {column["name"]: column for column in inspector.get_columns("job_applications")}
    expected = {
        "id": (Integer(), False), "company_name": (String(150), False),
        "job_title": (String(200), False), "location": (String(150), True),
        "status": (String(30), False), "application_date": (Date(), True),
        "job_description": (Text(), True), "created_at": (DateTime(timezone=True), False),
    }
    if columns.keys() != expected.keys():
        raise RuntimeError("Legacy application columns do not match the baseline")
    for name, (kind, nullable) in expected.items():
        column = columns[name]
        if not _baseline_type_matches(column["type"], kind, connection.dialect) or column["nullable"] != nullable:
            raise RuntimeError(f"Legacy column {name} does not match its baseline type/nullability")
        if column.get("computed") is not None or column.get("identity") is not None:
            raise RuntimeError(f"Legacy column {name} has unexpected generated attributes")
        default = column["default"]
        if name == "created_at":
            allowed = {"now()", "current_timestamp", "current_timestamp()"}
            if connection.dialect.name == "postgresql":
                allowed.add("current_timestamp(6)")
            if str(default).strip().lower() not in allowed:
                raise RuntimeError("Legacy creation timestamp default differs from baseline")
            if connection.dialect.name == "postgresql" and not column["type"].timezone:
                raise RuntimeError("Legacy creation timestamp must include timezone")
        elif name == "id" and connection.dialect.name == "postgresql":
            if (column.get("autoincrement") is not True or not re.fullmatch(
                r"""nextval\('(?:(?:public|"public")\.)?(?:job_applications_id_seq|"job_applications_id_seq")'::regclass\)""",
                str(default).strip(),
            )):
                raise RuntimeError("Legacy ID must use the original serial sequence")
        elif default is not None:
            raise RuntimeError(f"Legacy column {name} has an unexpected default")
    if connection.dialect.name == "sqlite":
        # SQLite reflects INT as Integer too, but only the exact INTEGER spelling
        # makes a primary key the rowid alias required by this baseline.
        declared = {row['name']: row['type'] for row in connection.exec_driver_sql(
            'PRAGMA table_info(job_applications)').mappings()}
        if declared['id'].upper() != 'INTEGER':
            raise RuntimeError("Legacy column id does not match its baseline type/nullability")
    if inspector.get_pk_constraint("job_applications")["constrained_columns"] != ["id"]:
        raise RuntimeError("Legacy primary key differs from baseline")
    if (inspector.get_foreign_keys("job_applications") or inspector.get_indexes("job_applications")
            or inspector.get_unique_constraints("job_applications") or inspector.get_check_constraints("job_applications")):
        raise RuntimeError("Legacy constraints/indexes differ from baseline")
    if connection.dialect.name == "postgresql":
        triggers = connection.scalar(text("SELECT count(*) FROM pg_trigger WHERE tgrelid = 'public.job_applications'::regclass AND NOT tgisinternal"))
        if triggers:
            raise RuntimeError("Legacy table has unexpected triggers")
        options = connection.scalar(text("""SELECT count(*) FROM pg_class
            WHERE oid = 'public.job_applications'::regclass AND
            (relkind <> 'r' OR relpersistence <> 'p' OR relrowsecurity OR relforcerowsecurity)"""))
        if options:
            raise RuntimeError("Legacy table options differ from baseline")
