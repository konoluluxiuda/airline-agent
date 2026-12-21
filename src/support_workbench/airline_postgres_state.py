"""A12 private, explicit PostgreSQL fixture deployment state.

Only initialization reads a separate provision configuration. Its role owns two
new schemas and seeds the fixed public benchmark. Normal API/worker startup
opens the app configuration, validates catalogs/permissions, and never migrates.
No existing instance, provider key, remote endpoint or model is discovered.
Queue and business effects remain two transactions; only lease time uses PG.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
from types import SimpleNamespace
from uuid import uuid4

from .airline.bootstrap import (
    ACCOUNT_ROLES, DEMO_ORDERS, SOURCE_FILES, UPSTREAM_COMMIT, SetupError,
    validate_port, validate_sources,
)
from .airline.contracts import HOST_RULE_VERSION, POLICY_SHA256, POLICY_VERSION
from .airline.repository import MIGRATION, PostgresRepository, StorageUnavailable
from .airline.service import AirlineService
from .airline_postgres import PostgresQueueStore, _PGConnection, _load_driver


PROJECT_ROOT = Path(__file__).resolve().parents[2]
RUNTIME_ROOT = PROJECT_ROOT / "runtime"
STATE_FILE = "postgres-agent-state.json"
CONFIG_FILE = "runtime-config.json"
CREDENTIALS_FILE = "credentials.json"
LICENSE_FILE = "LICENSE.tau2-bench"
MODE = "langchain-langgraph-rag-fixture-postgresql-queue"
KIND = "airline-a12-postgres"
RESERVED_AIRLINE_PORTS = frozenset({18195, 18197, 18198, 18200, 18201, 18204, 18205, 18210})
BUSINESS_SCHEMA = re.compile(r"airline_a12_[a-z0-9_]{1,32}\Z")
QUEUE_SCHEMA = re.compile(r"airline_q_a12_[a-z0-9_]{1,32}\Z")
BUSINESS_TABLES = frozenset({"airline_entities", "airline_members", "airline_operations",
                             "airline_audit", "airline_schema_migrations"})
AFTERSALES_TABLES = frozenset({"airline_aftersales_runs", "airline_aftersales_dispatches",
                             "airline_review_tasks"})
AFTERSALES_BUDGET_FILE = "postgres-aftersales-provider.sqlite3"
AFTERSALES_BUDGET_CONFIG = {"max_attempts": 64, "max_cost_microusd": 1_000_000}
AFTERSALES_LIVE_BUDGET_CONFIG = {"max_attempts": 10, "max_cost_microusd": 1_000_000}
QUEUE_TABLES = frozenset({"airline_agent_schema", "airline_queue_schema", "airline_pg_queue_schema",
                          "airline_agent_requests", "airline_agent_runs", "airline_agent_dispatches",
                          "airline_agent_events", "airline_queue_jobs"})
READ_ONLY_TABLES = frozenset({"airline_members", "airline_schema_migrations",
                             "airline_agent_schema", "airline_queue_schema", "airline_pg_queue_schema"})
MEMBER_LOCK_FUNCTION = "airline_member_for_update"
_INSTANCE = re.compile(r"[a-f0-9]{32}\Z")


@dataclass(frozen=True)
class PostgresState:
    path: Path
    workspace: str
    metadata: dict
    token_hashes: dict = field(repr=False)
    config: dict = field(repr=False)
    repository: object = field(default=None, repr=False)
    store: object = field(default=None, repr=False)
    consultation_library: object = field(default=None, repr=False)


def _json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2,
                       allow_nan=False) + "\n").encode()


def _no_pg_environment():
    # An explicit password avoids .pgpass fallback. Refuse ambient libpq
    # settings too, including service/servicefile, rather than reading them.
    if any(name.startswith("PG") for name in os.environ):
        raise SetupError("postgres_environment_not_allowed")


def _open_directory_chain(path):
    """Open absolute directory components without following any symlink."""
    descriptor = None
    try:
        path = Path(path)
        if not path.is_absolute() or ".." in path.parts:
            raise SetupError("private_path_must_be_absolute")
        descriptor = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
        for component in path.parts[1:]:
            next_fd = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                              dir_fd=descriptor)
            os.close(descriptor)
            descriptor = next_fd
        return descriptor
    except (OSError, ValueError, TypeError):
        if descriptor is not None:
            os.close(descriptor)
        raise SetupError("private_path_unavailable_or_symlink") from None


def _private_bytes(path, *, maximum=256 * 1024):
    parent_fd = descriptor = None
    try:
        path = Path(path)
        parent_fd = _open_directory_chain(path.parent)
        parent = os.fstat(parent_fd)
        if parent.st_uid != os.getuid() or stat.S_IMODE(parent.st_mode) & 0o022:
            raise SetupError("private_file_parent_not_owned_or_writable")
        descriptor = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=parent_fd)
        info = os.fstat(descriptor)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) & 0o077 or info.st_nlink != 1
                or info.st_size > maximum):
            raise SetupError("private_file_must_be_owned_regular_single_link")
        with os.fdopen(descriptor, "rb") as handle:
            descriptor = None
            body = handle.read(maximum + 1)
        if len(body) > maximum:
            raise SetupError("private_file_too_large")
        return body
    except (OSError, ValueError, TypeError):
        raise SetupError("private_file_unavailable") from None
    finally:
        if descriptor is not None:
            os.close(descriptor)
        if parent_fd is not None:
            os.close(parent_fd)


def _private_write(path, body):
    parent_fd = descriptor = None
    try:
        path = Path(path)
        parent_fd = _open_directory_chain(path.parent)
        info = os.fstat(parent_fd)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise SetupError("private_state_directory_required")
        descriptor = os.open(path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                             0o600, dir_fd=parent_fd)
        with os.fdopen(descriptor, "wb") as handle:
            descriptor = None
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
    except OSError:
        raise SetupError("private_state_write_failed") from None
    finally:
        if descriptor is not None:
            os.close(descriptor)
        if parent_fd is not None:
            os.close(parent_fd)


def state_path(value, *, must_exist=False, create_runtime=False):
    try:
        path = Path(value)
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        if (path.parent != RUNTIME_ROOT or ".." in path.parts
                or re.fullmatch(r"airline-a12-[A-Za-z0-9][A-Za-z0-9_-]{0,50}", path.name) is None):
            raise SetupError("new_airline_a12_state_required")
        if create_runtime:
            parent_fd = _open_directory_chain(RUNTIME_ROOT.parent)
            try:
                try:
                    os.mkdir(RUNTIME_ROOT.name, 0o700, dir_fd=parent_fd)
                except FileExistsError:
                    pass
            finally:
                os.close(parent_fd)
        parent_fd = _open_directory_chain(RUNTIME_ROOT)
        try:
            info = os.fstat(parent_fd)
            if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o022:
                raise SetupError("runtime_parent_not_owned_or_writable")
            try:
                info = os.stat(path.name, dir_fd=parent_fd, follow_symlinks=False)
            except FileNotFoundError:
                if must_exist:
                    raise SetupError("postgres_state_missing") from None
            else:
                if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                        or stat.S_IMODE(info.st_mode) & 0o077):
                    raise SetupError("private_a12_state_directory_required")
        finally:
            os.close(parent_fd)
        return path
    except (OSError, ValueError, TypeError):
        raise SetupError("postgres_state_path_unavailable") from None


def validate_dsn(value):
    """Parse a deliberately small libpq key=value subset with no driver/import.

    Exactly host/port/dbname/user/password are required. Single-quoted values
    and libpq backslash escapes are supported; URIs, duplicate/unknown fields,
    service/passfile/options, host lists and defaulted fields are rejected.
    Returned port is canonical decimal text. No environment is read here.
    """
    if (not isinstance(value, str) or not value.strip() or len(value) > 16384
            or any(ord(char) < 32 and char not in " \t\n\r" for char in value)):
        raise SetupError("explicit_complete_postgres_dsn_required")
    _no_pg_environment()
    result, cursor, length = {}, 0, len(value)
    while cursor < length:
        while cursor < length and value[cursor].isspace():
            cursor += 1
        if cursor == length:
            break
        match = re.match(r"[a-z_]+", value[cursor:])
        if match is None:
            raise SetupError("postgres_dsn_format_invalid")
        key = match.group()
        cursor += len(key)
        while cursor < length and value[cursor].isspace():
            cursor += 1
        if cursor == length or value[cursor] != "=":
            raise SetupError("postgres_dsn_format_invalid")
        cursor += 1
        while cursor < length and value[cursor].isspace():
            cursor += 1
        quoted = cursor < length and value[cursor] == "'"
        if quoted:
            cursor += 1
        chars, closed = [], not quoted
        while cursor < length:
            char = value[cursor]
            if quoted and char == "'":
                cursor += 1
                closed = True
                break
            if not quoted and char.isspace():
                break
            if char == "\\":
                cursor += 1
                if cursor == length:
                    raise SetupError("postgres_dsn_format_invalid")
                char = value[cursor]
            elif not quoted and char == "'":
                raise SetupError("postgres_dsn_format_invalid")
            chars.append(char)
            cursor += 1
        if not closed or (cursor < length and not value[cursor].isspace()):
            raise SetupError("postgres_dsn_format_invalid")
        if key in result or key not in {"host", "port", "dbname", "user", "password"}:
            raise SetupError("postgres_dsn_fields_invalid")
        result[key] = "".join(chars)
    if set(result) != {"host", "port", "dbname", "user", "password"} or any(not item for item in result.values()):
        raise SetupError("explicit_complete_postgres_dsn_required")
    host = result["host"]
    if host != "127.0.0.1" and (not host.startswith("/") or "," in host or ".." in Path(host).parts):
        raise SetupError("local_explicit_postgres_endpoint_required")
    if (not re.fullmatch(r"[0-9]{4,5}", result["port"])
            or not 1024 <= int(result["port"]) <= 65535):
        raise SetupError("independent_postgres_port_required")
    try:
        validate_port(int(result["port"]))
    except SetupError:
        raise SetupError("independent_postgres_port_required") from None
    if int(result["port"]) in RESERVED_AIRLINE_PORTS:
        raise SetupError("independent_postgres_port_required")
    result["port"] = str(int(result["port"]))
    for name in ("dbname", "user"):
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,62}", result[name]) is None:
            raise SetupError("postgres_database_or_role_invalid")
    if any(ord(char) < 32 or ord(char) == 127 for char in result["password"]):
        raise SetupError("postgres_dsn_format_invalid")
    return result


def _canonical_dsn(values):
    def quoted(value):
        return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"
    return " ".join(name + "=" + quoted(values[name]) for name in
                    ("host", "port", "dbname", "user", "password"))


def _parse_config(body, *, provision=False):
    try:
        value = json.loads(body)
        keys = {"format_version", "dsn"} if provision else {"format_version", "dsn", "business_schema", "queue_schema"}
        if type(value) is not dict or set(value) != keys or type(value["format_version"]) is not int or value["format_version"] != 1:
            raise SetupError("postgres_config_invalid")
        parsed = validate_dsn(value["dsn"])
        if not provision and (not isinstance(value["business_schema"], str)
                or BUSINESS_SCHEMA.fullmatch(value["business_schema"]) is None
                or not isinstance(value["queue_schema"], str)
                or QUEUE_SCHEMA.fullmatch(value["queue_schema"]) is None):
            raise SetupError("new_postgres_schemas_required")
        return dict(value)
    except (ValueError, TypeError, KeyError, UnicodeError):
        raise SetupError("postgres_config_invalid") from None


def read_config(path, *, provision=False):
    return _parse_config(_private_bytes(Path(path)), provision=provision)


def _validate_endpoint(config):
    _no_pg_environment()
    parsed = validate_dsn(config["dsn"])
    if parsed["host"].startswith("/"):
        host = Path(parsed["host"])
        if (host.name != "socket" or host.parent.parent != RUNTIME_ROOT
                or not host.parent.name.startswith("airline-a12-")):
            raise SetupError("new_a12_postgres_socket_required")
        descriptor = _open_directory_chain(host)
        try:
            info = os.fstat(descriptor)
            if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
                raise SetupError("postgres_socket_directory_must_be_private")
        finally:
            os.close(descriptor)
    return parsed


def _identifier(value):
    # Only identifiers already checked by configuration or fixed catalog names.
    return '"' + value.replace('"', '""') + '"'


@contextmanager
def _connection(dsn, *, autocommit=False):
    driver, raw = _load_driver(), None
    try:
        raw = driver.connect(dsn, connect_timeout=3, autocommit=autocommit,
            application_name="airline-a12-state", options=("-c search_path= "
            "-c statement_timeout=10000 -c lock_timeout=3000 -c idle_in_transaction_session_timeout=10000"))
        yield raw
        if not autocommit:
            raw.commit()
    except (SetupError, StorageUnavailable):
        if raw is not None and not autocommit:
            raw.rollback()
        raise
    except driver.Error:
        if raw is not None and not autocommit:
            try:
                raw.rollback()
            except driver.Error:
                pass
        raise SetupError("postgres_operation_unavailable") from None
    finally:
        if raw is not None:
            try:
                raw.close()
            except driver.Error:
                pass


def _catalog(raw, schema):
    # Reuse the frozen A11 canonical catalog algorithm (no SQLite/runtime IO).
    return PostgresQueueStore._catalog(SimpleNamespace(schema=schema), _PGConnection(raw))


class RuntimePostgresRepository(PostgresRepository):
    """Open/validate only: initialize contains no CREATE/migration/seed path."""

    def __init__(self, dsn, schema, *, expected_catalog):
        super().__init__(dsn, schema)
        self.expected_catalog = expected_catalog

    def initialize(self):
        try:
            with _connection(self._dsn) as raw:
                raw.execute("SET TRANSACTION READ ONLY")
                raw.execute("SET LOCAL search_path TO " + _identifier(self.schema) + ", pg_catalog")
                if _catalog(raw, self.schema) != self.expected_catalog:
                    raise SetupError("postgres_business_catalog_mismatch")
                expected = hashlib.sha256(MIGRATION.read_bytes()).hexdigest()
                history = raw.execute("SELECT version,sha256 FROM airline_schema_migrations ORDER BY version").fetchall()
                if history != [(1, expected)]:
                    raise SetupError("postgres_business_migration_mismatch")
            self._initialized = True
        except OSError:
            raise SetupError("postgres_business_migration_unavailable") from None

    @staticmethod
    def _executor(raw, driver):
        execute = PostgresRepository._executor(raw, driver)

        def runtime_execute(query, parameters=()):
            # PG requires UPDATE privilege even for SELECT ... FOR UPDATE.
            # A narrow owner function preserves the original membership row
            # lock without granting the app mutation of identities/roles.
            if query == ("SELECT role,owner_id,active FROM airline_members "
                         "WHERE workspace=? AND actor_id=? FOR UPDATE"):
                query = "SELECT role,owner_id,active FROM " + MEMBER_LOCK_FUNCTION + "(?,?)"
            return execute(query, parameters)
        return runtime_execute


def _role_basics(raw, expected_user):
    row = raw.execute("SELECT current_user,r.rolsuper,r.rolcreatedb,r.rolcreaterole,"
                      "r.rolreplication,r.rolbypassrls,r.rolcanlogin "
                      "FROM pg_catalog.pg_roles r WHERE r.rolname=current_user").fetchone()
    if row is None or row[0] != expected_user or any(row[1:6]) or not row[6]:
        raise SetupError("postgres_runtime_role_must_be_unprivileged")
    elevated = raw.execute("SELECT has_database_privilege(current_user,current_database(),'CREATE'),"
                           "has_database_privilege(current_user,current_database(),'TEMP'),"
                           "(SELECT datdba=(SELECT oid FROM pg_catalog.pg_roles WHERE rolname=current_user) "
                           "FROM pg_catalog.pg_database WHERE datname=current_database()),"
                           "EXISTS(SELECT 1 FROM pg_catalog.pg_auth_members m JOIN pg_catalog.pg_roles r "
                           "ON r.oid=m.member WHERE r.rolname=current_user),"
                           "EXISTS(SELECT 1 FROM pg_catalog.pg_namespace n WHERE n.nspname !~ '^pg_' "
                           "AND n.nspname<>'information_schema' AND has_schema_privilege(current_user,n.oid,'CREATE'))").fetchone()
    if elevated is None or any(elevated):
        raise SetupError("postgres_runtime_role_must_not_own_or_create")


def _business_tables(*, aftersales, pdf_consultation):
    tables = BUSINESS_TABLES | AFTERSALES_TABLES if aftersales else BUSINESS_TABLES
    if pdf_consultation:
        from .airline.postgres_consultation_history import CONSULTATION_TABLES

        tables |= CONSULTATION_TABLES
    return tables


def validate_runtime_role(config, *, aftersales=False, pdf_consultation=False):
    parsed = _validate_endpoint(config)
    with _connection(config["dsn"]) as raw:
        raw.execute("SET TRANSACTION READ ONLY")
        _role_basics(raw, parsed["user"])
        business_tables = _business_tables(aftersales=aftersales, pdf_consultation=pdf_consultation)
        for schema, tables in ((config["business_schema"], business_tables), (config["queue_schema"], QUEUE_TABLES)):
            row = raw.execute("SELECT n.nspowner=(SELECT oid FROM pg_catalog.pg_roles WHERE rolname=current_user),"
                              "has_schema_privilege(current_user,n.oid,'USAGE'),"
                              "has_schema_privilege(current_user,n.oid,'CREATE') "
                              "FROM pg_catalog.pg_namespace n WHERE n.nspname=%s", (schema,)).fetchone()
            if row != (False, True, False):
                raise SetupError("postgres_runtime_schema_privileges_invalid")
            actual = raw.execute("SELECT c.relname,c.relowner=(SELECT oid FROM pg_catalog.pg_roles WHERE rolname=current_user),"
                "has_table_privilege(current_user,c.oid,'SELECT'),has_table_privilege(current_user,c.oid,'INSERT'),"
                "has_table_privilege(current_user,c.oid,'UPDATE'),has_table_privilege(current_user,c.oid,'DELETE'),"
                "has_table_privilege(current_user,c.oid,'TRUNCATE'),has_table_privilege(current_user,c.oid,'REFERENCES'),"
                "has_table_privilege(current_user,c.oid,'TRIGGER') "
                "FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace "
                "WHERE n.nspname=%s AND c.relkind='r' ORDER BY c.relname", (schema,)).fetchall()
            if {row[0] for row in actual} != tables:
                raise SetupError("postgres_runtime_tables_invalid")
            for row in actual:
                mutates = row[0] not in READ_ONLY_TABLES
                if row[1:] != (False, True, mutates, mutates, False, False, False, False):
                    raise SetupError("postgres_runtime_table_privileges_invalid")
            sequences = raw.execute("SELECT c.relowner=(SELECT oid FROM pg_catalog.pg_roles WHERE rolname=current_user),"
                "has_sequence_privilege(current_user,c.oid,'USAGE'),has_sequence_privilege(current_user,c.oid,'SELECT'),"
                "has_sequence_privilege(current_user,c.oid,'UPDATE') "
                "FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace "
                "WHERE n.nspname=%s AND c.relkind='S'", (schema,)).fetchall()
            if any(row != (False, True, True, False) for row in sequences):
                raise SetupError("postgres_runtime_sequence_privileges_invalid")
            functions = raw.execute("SELECT p.proname,p.prosecdef,"
                "p.proowner=(SELECT oid FROM pg_catalog.pg_roles WHERE rolname=current_user),"
                "has_function_privilege(current_user,p.oid,'EXECUTE') "
                "FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace "
                "WHERE n.nspname=%s ORDER BY p.proname", (schema,)).fetchall()
            expected_functions = [(MEMBER_LOCK_FUNCTION, True, False, True)] if schema == config["business_schema"] else []
            if functions != expected_functions:
                raise SetupError("postgres_runtime_function_privileges_invalid")


def _init_key(schema):
    return int.from_bytes(hashlib.sha256(("airline-a12-provision:" + schema).encode()).digest()[:8], "big", signed=True)


def provision_database(config, provision, workspace, db, policy, actors, *, aftersales=False, pdf_consultation=False):
    """Setup-only; session locks cover seeding/grants across separate connections.

    Any failure leaves the isolated partial schemas/state for inspection. Neither
    an existing schema nor a failed seed is erased, repaired or reused here.
    """
    runtime, setup = _validate_endpoint(config), _validate_endpoint(provision)
    if (any(runtime[name] != setup[name] for name in ("host", "port", "dbname"))
            or runtime["user"] == setup["user"]):
        raise SetupError("postgres_setup_runtime_roles_must_be_separate")
    # Verify the app identity before any schema creation, without requiring its
    # eventual table grants yet. Role defaults must already forbid DDL/TEMP.
    with _connection(config["dsn"]) as raw:
        raw.execute("SET TRANSACTION READ ONLY")
        _role_basics(raw, runtime["user"])
    with _connection(provision["dsn"], autocommit=True) as lock:
        if lock.execute("SELECT current_user").fetchone() != (setup["user"],):
            raise SetupError("postgres_setup_identity_mismatch")
        for schema in sorted((config["business_schema"], config["queue_schema"])):
            lock.execute("SELECT pg_catalog.pg_advisory_lock(%s)", (_init_key(schema),))
        existing = lock.execute("SELECT nspname FROM pg_catalog.pg_namespace WHERE nspname=ANY(%s)",
                                ([config["business_schema"], config["queue_schema"]],)).fetchall()
        if existing:
            raise SetupError("postgres_existing_schema_init_refused")
        lock.execute("CREATE SCHEMA " + _identifier(config["business_schema"]))
        repository = PostgresRepository(provision["dsn"], config["business_schema"])
        service = AirlineService(repository, workspace=workspace)
        service.seed_snapshot(db, policy, actors)
        queue = PostgresQueueStore(provision["dsn"], config["queue_schema"], create=True)
        business_tables = _business_tables(aftersales=aftersales, pdf_consultation=pdf_consultation)
        if aftersales:
            from .airline.aftersales_run_store import initialize_aftersales_runs
            from .airline.aftersales_provider_dispatch import initialize_aftersales_provider_runs
            from .airline.manual_review_store import initialize_review_tasks

            initialize_aftersales_runs(repository, workspace)
            initialize_aftersales_provider_runs(repository, workspace)
            initialize_review_tasks(repository, workspace)
        if pdf_consultation:
            from .airline.postgres_consultation_history import initialize_postgres_consultations

            initialize_postgres_consultations(repository, workspace)
        with _connection(provision["dsn"]) as raw:
            role = _identifier(runtime["user"])
            business = _identifier(config["business_schema"])
            # Fixed SQL/body/schema: no arbitrary function arguments become SQL.
            # The function only reads and locks the selected membership row.
            raw.execute("CREATE FUNCTION " + business + "." + MEMBER_LOCK_FUNCTION +
                "(p_workspace TEXT,p_actor_id TEXT) RETURNS TABLE(role TEXT,owner_id TEXT,active INTEGER) "
                "LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path=pg_catalog AS $member$ "
                "SELECT m.role,m.owner_id,m.active FROM " + business + ".airline_members m "
                "WHERE m.workspace=p_workspace AND m.actor_id=p_actor_id FOR UPDATE $member$")
            signature = business + "." + MEMBER_LOCK_FUNCTION + "(TEXT,TEXT)"
            raw.execute("REVOKE ALL ON FUNCTION " + signature + " FROM PUBLIC, " + role)
            raw.execute("GRANT EXECUTE ON FUNCTION " + signature + " TO " + role)
            for schema, tables in ((config["business_schema"], business_tables), (config["queue_schema"], QUEUE_TABLES)):
                name = _identifier(schema)
                raw.execute("REVOKE ALL ON SCHEMA " + name + " FROM PUBLIC, " + role)
                raw.execute("GRANT USAGE ON SCHEMA " + name + " TO " + role)
                raw.execute("REVOKE ALL ON ALL TABLES IN SCHEMA " + name + " FROM PUBLIC, " + role)
                raw.execute("REVOKE ALL ON ALL SEQUENCES IN SCHEMA " + name + " FROM PUBLIC, " + role)
                for table in sorted(tables):
                    grants = "SELECT" if table in READ_ONLY_TABLES else "SELECT, INSERT, UPDATE"
                    raw.execute("GRANT " + grants + " ON TABLE " + name + "." + _identifier(table) + " TO " + role)
                raw.execute("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA " + name + " TO " + role)
        # ACL changes are intentional structural changes. Only the schema owner
        # refreshes the A11 fingerprint; the runtime metadata grant is SELECT.
        with queue._connection() as raw:
            queue._lock(raw)
            queue._search_path(raw)
            queue_catalog = queue._catalog(raw)
            raw.execute("UPDATE airline_pg_queue_schema SET catalog_sha256=? WHERE version=1", (queue_catalog,))
            raw.commit()
        with _connection(provision["dsn"]) as raw:
            raw.execute("SET LOCAL search_path TO " + _identifier(config["business_schema"]) + ", pg_catalog")
            business_catalog = _catalog(raw, config["business_schema"])
    validate_runtime_role(config, aftersales=aftersales, pdf_consultation=pdf_consultation)
    # Complete the app-role acceptance BEFORE a ready marker can be written.
    opened_repository = RuntimePostgresRepository(config["dsn"], config["business_schema"],
                                                  expected_catalog=business_catalog)
    opened_repository.initialize()
    opened_queue = PostgresQueueStore(config["dsn"], config["queue_schema"])
    if opened_queue._catalog_sha256 != queue_catalog:
        raise SetupError("postgres_queue_catalog_binding_mismatch")
    return {"business_catalog_sha256": business_catalog, "queue_catalog_sha256": queue_catalog}


DEMO_TRAVELER_OWNER = "interview-demo-traveler"


def _interview_snapshot(source_db):
    """Give the demo traveler the three sample bookings and their payment methods."""
    users = source_db["users"].copy()
    reservations = source_db["reservations"].copy()
    if DEMO_TRAVELER_OWNER in users:
        raise SetupError("demo_traveler_owner_collision")
    methods = {}
    for order_id in DEMO_ORDERS.values():
        order = reservations[order_id]
        for method_id, method in users[order["user_id"]]["payment_methods"].items():
            if method_id in methods and methods[method_id] != method:
                raise SetupError("demo_payment_method_collision")
            methods[method_id] = method
        reservations[order_id] = {**order, "user_id": DEMO_TRAVELER_OWNER}
    users[DEMO_TRAVELER_OWNER] = {"user_id": DEMO_TRAVELER_OWNER, "payment_methods": methods}
    return {**source_db, "users": users, "reservations": reservations}


def _account_specs(source_db, demo_account_picker):
    if demo_account_picker:
        return {"traveler": ("traveler", DEMO_TRAVELER_OWNER, None), "operator": ("operator", None, None)}
    specs = {}
    for alias, role in ACCOUNT_ROLES.items():
        order_id = DEMO_ORDERS.get(alias)
        owner = source_db["reservations"][order_id]["user_id"] if order_id else None
        specs[alias] = (role, owner, order_id)
    return specs


def _accounts(specs):
    accounts, actors, credentials = {}, {}, {}
    for alias, (role, owner, order_id) in specs.items():
        actor_id = alias + "-" + uuid4().hex
        accounts[alias] = {"actor_id": actor_id, "role": role, "owner_id": owner,
                           "source_reservation_id": order_id}
        actors[actor_id] = {"role": role, "owner_id": owner}
        credentials[alias] = {"actor_id": actor_id, "token": secrets.token_urlsafe(32)}
    return accounts, actors, credentials


def _index(index):
    if index is None:
        from .airline.policy_index import PolicyIndex
        index = PolicyIndex.load()
    return index


def initialize_state(value, config_path, provision_path, *, index=None, aftersales=False, aftersales_live=False,
                     pdf_corpus=None, demo_account_picker=False):
    if aftersales_live and not aftersales:
        raise SetupError("postgres_aftersales_mode_mismatch")
    if demo_account_picker and not aftersales:
        raise SetupError("demo_account_picker_requires_aftersales")
    # Parse/validate public sources before creating any missing runtime parent.
    config, provision = read_config(config_path), read_config(provision_path, provision=True)
    _validate_endpoint(config)
    _validate_endpoint(provision)
    db, policy, license_bytes, provenance = validate_sources()
    index = _index(index)
    path = state_path(value, create_runtime=True)
    if path.exists():
        raise SetupError("state_already_exists_init_refused")
    instance_id = uuid4().hex
    workspace = "airline-a12-" + instance_id
    accounts, actors, credentials = _accounts(_account_specs(db, demo_account_picker))
    if demo_account_picker:
        db = _interview_snapshot(db)
    parent_fd = _open_directory_chain(path.parent)
    try:
        try:
            os.mkdir(path.name, 0o700, dir_fd=parent_fd)
        except FileExistsError:
            raise SetupError("state_already_exists_init_refused") from None
    finally:
        os.close(parent_fd)
    corpus_sha = None
    if pdf_corpus is not None:
        from .airline.postgres_pdf_corpus import CORPUS_DIRECTORY, copy_corpus

        corpus_sha = copy_corpus(pdf_corpus, path / CORPUS_DIRECTORY)
    config_bytes = _json_bytes(config)
    _private_write(path / CONFIG_FILE, config_bytes)
    _private_write(path / LICENSE_FILE, license_bytes)
    _private_write(path / CREDENTIALS_FILE, _json_bytes({"format_version": 1,
        "instance_id": instance_id, "workspace": workspace, "accounts": credentials}))
    options = {"aftersales": True} if aftersales else {}
    if corpus_sha is not None:
        options["pdf_consultation"] = True
    catalogs = provision_database(config, provision, workspace, db, policy, actors, **options)
    metadata = {
        "format_version": 1, "kind": KIND, "status": "ready",
        "instance_id": instance_id, "workspace": workspace, "runtime_mode": MODE,
        "storage_mode": "postgresql", "queue_backend": "postgresql-schema-advisory-lock",
        "config_file": CONFIG_FILE, "config_sha256": hashlib.sha256(config_bytes).hexdigest(),
        "credentials_file": CREDENTIALS_FILE, "license_file": LICENSE_FILE,
        "business_schema": config["business_schema"], "queue_schema": config["queue_schema"],
        **catalogs, "accounts": accounts,
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "upstream_commit": UPSTREAM_COMMIT, "sources": provenance,
        "policy_version": POLICY_VERSION, "host_rule_version": HOST_RULE_VERSION,
        "scenario_clock": {"value": "2024-05-15 15:00:00 EST", "kind": "benchmark_scenario_clock_not_effective_date"},
        "effective_from": None, "effective_to": None,
        "data_kind": "public_simulated_benchmark_snapshot_not_live_airline",
        "seed_counts": {"profiles": 500 + int(demo_account_picker), "reservations": 2000,
                        "flight_instances": 9000, "members": len(accounts), "policies": 1},
        "real_model_configured": False, "provider_calls": 0,
        "automatic_lost_work_retry": False, "runtime_policy_index_active": True,
        "policy_index": index.metadata(),
        "framework": {"langchain": "1.3.14", "langgraph": "1.2.10"},
        "business_queue_atomic": False, "queue_clock": "postgresql-clock_timestamp",
        "business_clock": "host-clock",
    }
    if demo_account_picker:
        metadata["demo_account_picker"] = True
    if aftersales:
        from .airline.provider_store import ProviderBudgetStore

        budget = AFTERSALES_LIVE_BUDGET_CONFIG if aftersales_live else AFTERSALES_BUDGET_CONFIG
        ProviderBudgetStore(path / AFTERSALES_BUDGET_FILE, workspace=workspace, **budget)
        metadata["aftersales_fixture"] = not aftersales_live
        if aftersales_live:
            metadata["aftersales_provider"] = "deepseek-v2"
            options["aftersales_live"] = True
        metadata["booking_end"] = max(day for flight in db["flights"].values() for day in flight["dates"])
    if corpus_sha is not None:
        metadata["pdf_corpus_sha256"] = corpus_sha
    # Ready marker is last. Provision config/DSN/path is never copied to state.
    _private_write(path / STATE_FILE, _json_bytes(metadata))
    return load_state(path, index=index, **options)


def load_state(value, *, index=None, aftersales=False, aftersales_live=False, pdf_consultation=False):
    """Open only one explicit A12 instance, using its runtime identity, no DDL.

    Initial actor metadata is a demonstration hint, not current authorization.
    Membership revocation/role/ownership changes are checked by the Service at
    each request/dispatch; startup deliberately does not demand initial active.
    """
    if aftersales_live and not aftersales:
        raise SetupError("postgres_aftersales_mode_mismatch")
    path = state_path(value, must_exist=True)
    try:
        metadata = json.loads(_private_bytes(path / STATE_FILE))
        config_body = _private_bytes(path / CONFIG_FILE)
        config = _parse_config(config_body)
        credentials = json.loads(_private_bytes(path / CREDENTIALS_FILE))
        index = _index(index)
        if (type(metadata) is not dict or metadata.get("format_version") != 1
                or metadata.get("kind") != KIND or metadata.get("status") != "ready"
                or metadata.get("runtime_mode") != MODE or metadata.get("storage_mode") != "postgresql"
                or metadata.get("queue_backend") != "postgresql-schema-advisory-lock"
                or metadata.get("config_file") != CONFIG_FILE
                or metadata.get("credentials_file") != CREDENTIALS_FILE
                or metadata.get("license_file") != LICENSE_FILE
                or metadata.get("config_sha256") != hashlib.sha256(config_body).hexdigest()
                or metadata.get("business_schema") != config["business_schema"]
                or metadata.get("queue_schema") != config["queue_schema"]
                or not isinstance(metadata.get("instance_id"), str)
                or _INSTANCE.fullmatch(metadata["instance_id"]) is None
                or metadata.get("workspace") != "airline-a12-" + metadata["instance_id"]
                or metadata.get("upstream_commit") != UPSTREAM_COMMIT
                or metadata.get("policy_version") != POLICY_VERSION
                or metadata.get("host_rule_version") != HOST_RULE_VERSION
                or metadata.get("real_model_configured") is not False
                or metadata.get("provider_calls") != 0
                or metadata.get("automatic_lost_work_retry") is not False
                or metadata.get("runtime_policy_index_active") is not True
                or metadata.get("policy_index") != index.metadata()
                or metadata.get("framework") != {"langchain": "1.3.14", "langgraph": "1.2.10"}
                or metadata.get("aftersales_fixture", False) is not (aftersales and not aftersales_live)
                or metadata.get("aftersales_provider") != ("deepseek-v2" if aftersales_live else None)
                or metadata.get("business_queue_atomic") is not False
                or metadata.get("queue_clock") != "postgresql-clock_timestamp"
                or metadata.get("business_clock") != "host-clock"):
            raise SetupError("postgres_state_marker_mismatch")
        for name in ("business_catalog_sha256", "queue_catalog_sha256"):
            if not isinstance(metadata.get(name), str) or re.fullmatch(r"[a-f0-9]{64}", metadata[name]) is None:
                raise SetupError("postgres_state_catalog_binding_invalid")
        corpus_sha = metadata.get("pdf_corpus_sha256")
        library = None
        if pdf_consultation:
            if not isinstance(corpus_sha, str) or re.fullmatch(r"[a-f0-9]{64}", corpus_sha) is None:
                raise SetupError("postgres_pdf_catalog_binding_invalid")
            from .airline.postgres_pdf_corpus import CORPUS_DIRECTORY, open_corpus

            library = open_corpus(path / CORPUS_DIRECTORY, corpus_sha)
        elif corpus_sha is not None:
            raise SetupError("postgres_pdf_mode_mismatch")
        demo_account_picker = metadata.get("demo_account_picker", False)
        if type(demo_account_picker) is not bool or (demo_account_picker and not aftersales):
            raise SetupError("demo_account_picker_requires_aftersales")
        db, policy, _, provenance = validate_sources()
        specs = _account_specs(db, demo_account_picker)
        if (type(credentials) is not dict or credentials.get("format_version") != 1
                or credentials.get("instance_id") != metadata["instance_id"]
                or credentials.get("workspace") != metadata["workspace"]
                or set(credentials.get("accounts", {})) != set(specs)
                or set(metadata.get("accounts", {})) != set(specs)):
            raise SetupError("postgres_state_credentials_mismatch")
        if metadata.get("sources") != provenance:
            raise SetupError("postgres_state_source_mismatch")
        if aftersales and metadata.get("booking_end") != max(
            day for flight in db["flights"].values() for day in flight["dates"]
        ):
            raise SetupError("postgres_booking_end_mismatch")
        if hashlib.sha256(_private_bytes(path / LICENSE_FILE)).hexdigest() != SOURCE_FILES["license"]["sha256"]:
            raise SetupError("postgres_state_license_mismatch")
        token_hashes, actor_ids = {}, set()
        for alias, (role, owner, order) in specs.items():
            account, credential = metadata["accounts"][alias], credentials["accounts"][alias]
            actor_id, token = account["actor_id"], credential["token"]
            if (account.get("role") != role or account.get("owner_id") != owner
                    or account.get("source_reservation_id") != order
                    or not isinstance(actor_id, str)
                    or re.fullmatch(re.escape(alias) + r"-[a-f0-9]{32}", actor_id) is None
                    or credential.get("actor_id") != actor_id or actor_id in actor_ids
                    or not isinstance(token, str) or re.fullmatch(r"[A-Za-z0-9_-]{43}", token) is None):
                raise SetupError("postgres_state_identity_invalid")
            digest = hashlib.sha256(token.encode()).hexdigest()
            if digest in token_hashes:
                raise SetupError("postgres_state_duplicate_token")
            actor_ids.add(actor_id)
            token_hashes[digest] = actor_id
        if pdf_consultation:
            validate_runtime_role(config, aftersales=aftersales, pdf_consultation=True)
        elif aftersales:
            validate_runtime_role(config, aftersales=True)
        else:
            validate_runtime_role(config)
        repository = RuntimePostgresRepository(config["dsn"], config["business_schema"],
                                               expected_catalog=metadata["business_catalog_sha256"])
        repository.initialize()
        store = PostgresQueueStore(config["dsn"], config["queue_schema"])
        if store._catalog_sha256 != metadata["queue_catalog_sha256"]:
            raise SetupError("postgres_queue_catalog_binding_mismatch")
        with repository.transaction(metadata["workspace"]) as tx:
            active = tx.get("policy", "active")
            if (active is None or active["data"].get("active") is not True
                    or active["data"].get("policy_version") != POLICY_VERSION
                    or active["data"].get("sha256") != POLICY_SHA256
                    or active["data"].get("text") != policy):
                raise SetupError("postgres_active_policy_mismatch")
        return PostgresState(path, metadata["workspace"], metadata, token_hashes,
                             config, repository, store, library)
    except (ValueError, TypeError, KeyError, UnicodeError):
        raise SetupError("postgres_state_structure_invalid") from None
