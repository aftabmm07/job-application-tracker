"""Private creation receipts and live Docker identity checks. No import-time I/O."""
from contextlib import contextmanager
from datetime import datetime
import fcntl
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import socket
import stat
import subprocess
import time

from scripts.postgres_test_harness import TestTarget, UnsafeTestTarget

# None selects the effective user's private, persistent state directory. Tests
# replace ROOT with an isolated temporary directory; no environment override exists.
ROOT = None
TTL_SECONDS = 7200
IMAGE = 'postgres:17-bookworm'
DATA = '/var/lib/postgresql/data'
OPTIONS = {'com.docker.network.bridge.enable_icc': 'false',
           'com.docker.network.bridge.host_binding_ipv4': '127.0.0.1'}
ACTIVE = {'provisioning', 'validating', 'testing', 'cleaning'}
BROWSER_MAX_SECONDS = 900


def refuse():
    raise UnsafeTestTarget('Isolated creation provenance verification failed')


def docker(args, context=None, environment=None, address=None):
    """Never inherit remote endpoints; capture output, including inspect secrets."""
    if any(key in os.environ for key in ('DOCKER_HOST', 'DOCKER_CONTEXT', 'DOCKER_TLS_VERIFY', 'DOCKER_CERT_PATH')):
        refuse()
    if address is not None and (context is not None or not address.startswith('unix:///')):
        refuse()
    selector = ['--host', address] if address is not None else (['--context', context] if context else [])
    command = ['docker'] + selector + list(args)
    try:
        return subprocess.run(command, env=environment, capture_output=True, text=True,
                              check=True, timeout=30).stdout.strip()
    except Exception:
        raise UnsafeTestTarget('Isolated Docker operation failed; manual review required') from None


def endpoint():
    context = docker(['context', 'show'])
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}', context):
        refuse()
    result = json.loads(docker(['context', 'inspect', context]))[0]
    address = result['Endpoints']['docker']['Host']
    # Local Unix sockets only: no SSH, TCP, remote daemons or endpoint defaults.
    if not address.startswith('unix:///'):
        refuse()
    daemon = docker(['info', '--format', '{{.ID}}'], context)
    if not daemon:
        refuse()
    return {'context': context, 'endpoint': address, 'daemon_id': daemon}



def docker_mutation(args, receipt, environment=None):
    """Revalidate immediately, then bypass mutable context resolution for writes."""
    return pinned_docker(args, receipt, environment)


def pinned_docker(args, receipt, environment=None):
    """Bind every recovery read and write to the saved local daemon."""
    expected = receipt['docker']
    if endpoint() != expected:
        refuse()
    address = expected['endpoint']
    if docker(['info', '--format', '{{.ID}}'], address=address) != expected['daemon_id']:
        refuse()
    return docker(args, environment=environment, address=address)


def process_identity(pid=None):
    pid = os.getpid() if pid is None else pid
    try:
        boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
        fields = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
        return {'pid': pid, 'boot_id': boot, 'start_ticks': fields[19]}
    except (OSError, ValueError, IndexError):
        raise UnsafeTestTarget('Operation lease process is unavailable') from None


def receipt_path(run_id):
    if not re.fullmatch(r'[0-9a-f]{32}', run_id):
        refuse()
    return receipt_root() / run_id / 'receipt.json'


def receipt_root():
    if ROOT is not None:
        return ROOT
    home = Path(pwd.getpwuid(os.geteuid()).pw_dir)
    if not home.is_absolute() or home == Path('/'):
        refuse()
    return home / '.local' / 'state' / 'jobtracker-postgres-tests'


def _directory(path, *, private=False):
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, os.geteuid())
            or stat.S_IMODE(info.st_mode) & 0o022
            or (private and (info.st_uid != os.geteuid()
                             or stat.S_IMODE(info.st_mode) != 0o700))):
        refuse()
    return info


def _root_directory(create=False):
    root = receipt_root()
    if ROOT is not None:  # Existing offline fixtures provide an isolated root.
        _directory(root)
        return root
    current = Path('/')
    for part in root.parts[1:]:
        child = current / part
        if create and not child.exists() and part in ('.local', 'state', 'jobtracker-postgres-tests'):
            child.mkdir(mode=0o700)
            _sync_directory(current)
        _directory(child, private=part == 'jobtracker-postgres-tests')
        current = child
    return root


def _sync_directory(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _regular_file(path):
    info = path.lstat()
    if not _valid_receipt_file(info):
        refuse()
    return info


def _valid_receipt_file(info):
    return (stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1
            and 0 <= info.st_size <= 32768)


def check_file(path):
    path = Path(path)
    root = _root_directory()
    if (not path.is_absolute() or path.parent.parent != root
            or path.name != 'receipt.json'
            or path != receipt_path(path.parent.name)):
        refuse()
    _directory(path.parent, private=True)
    _regular_file(path.parent / '.lock')
    _regular_file(path)
    return path


def read_receipt(path=None):
    try:
        path = check_file(path or os.environ.get('PG_TEST_RECEIPT', ''))
        expected = _regular_file(path)
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(descriptor) as stream:
            opened = os.fstat(stream.fileno())
            if ((opened.st_dev, opened.st_ino) != (expected.st_dev, expected.st_ino)
                    or not _valid_receipt_file(opened)):
                refuse()
            receipt = json.load(stream)
        target = TestTarget(receipt['run_id'], receipt['password'])
        if (path != receipt_path(target.run_id) or receipt['version'] != 1
                or not 0 <= time.time() - receipt['issued_at'] <= TTL_SECONDS
                or receipt['approved'] != approved_configuration(target)):
            refuse()
        if receipt['state'] not in {'creating', 'failed'}:
            if (not re.fullmatch(r'[0-9a-f]{64}', receipt['container_id'])
                    or not re.fullmatch(r'[0-9a-f]{64}', receipt['network_id'])
                    or not re.fullmatch(r'sha256:[0-9a-f]{64}', receipt['image_id'])):
                refuse()
            created = datetime.fromisoformat(receipt['container_created'].replace('Z', '+00:00')).timestamp()
            if not receipt['issued_at'] - 2 <= created <= time.time() + 2:
                refuse()
        from scripts.postgres_test_reporting import register_secret
        register_secret(receipt['password'])
        return receipt
    except UnsafeTestTarget:
        raise
    except Exception:
        raise UnsafeTestTarget('Missing, stale or invalid isolated creation receipt') from None


def approved_configuration(target):
    return {'name': target.container, 'role': target.role,
            'databases': [target.database(case) for case in ('api', 'fresh', 'legacy', 'bigint', 'char', 'timestamp')],
            'host': '127.0.0.1', 'port': 55433, 'pgdata': DATA, 'tmpfs': 'rw,nosuid,size=1g',
            'image_tag': IMAGE, 'network_name': target.container + '-net', 'network_options': OPTIONS,
            'network_architecture': 'host-loopback-bridge-v2'}


def write_receipt(stream, receipt):
    stream.write(receipt)


class ReceiptHandle:
    """Stable lock inode; receipt inode may change after atomic replacement."""

    def __init__(self, path, lock_descriptor, receipt_identity=None):
        self.path = path
        self.lock_descriptor = lock_descriptor
        locked = os.fstat(lock_descriptor)
        self.lock_identity = (locked.st_dev, locked.st_ino)
        directory = path.parent.lstat()
        self.directory_identity = (directory.st_dev, directory.st_ino)
        self.receipt_identity = receipt_identity
        self.poisoned = False

    def __enter__(self):
        return self

    def __exit__(self, *_):
        os.close(self.lock_descriptor)

    def write(self, receipt):
        if self.poisoned:
            refuse()
        self.poisoned = True  # A failed/uncertain write cannot authorize mutation.
        _root_directory()
        directory = _directory(self.path.parent, private=True)
        lock = _regular_file(self.path.parent / '.lock')
        if ((directory.st_dev, directory.st_ino) != self.directory_identity
                or (lock.st_dev, lock.st_ino) != self.lock_identity):
            refuse()
        self._check_destination()
        temporary = self.path.parent / ('.receipt-' + secrets.token_hex(16))
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        initial = os.fstat(descriptor)
        temporary_identity = (initial.st_dev, initial.st_ino)
        replaced = False
        try:
            if not _valid_receipt_file(initial):
                refuse()
            data = json.dumps(receipt).encode('utf-8')
            if len(data) > 32768:
                refuse()
            with os.fdopen(descriptor, 'wb', closefd=False) as output:
                output.write(data)
                output.flush()
                os.fsync(descriptor)
            synchronized = os.fstat(descriptor)
            if (not _valid_receipt_file(synchronized)
                    or (synchronized.st_dev, synchronized.st_ino) != temporary_identity
                    or synchronized.st_size != len(data)):
                refuse()
            directory = _directory(self.path.parent, private=True)
            lock = _regular_file(self.path.parent / '.lock')
            if ((directory.st_dev, directory.st_ino) != self.directory_identity
                    or (lock.st_dev, lock.st_ino) != self.lock_identity):
                refuse()
            temporary_info = _regular_file(temporary)
            if (temporary_info.st_dev, temporary_info.st_ino) != temporary_identity:
                refuse()
            self._check_destination()
            os.replace(temporary, self.path)
            replaced = True
            installed = _regular_file(self.path)
            if (installed.st_dev, installed.st_ino) != temporary_identity:
                refuse()
            _sync_directory(self.path.parent)
            self.receipt_identity = temporary_identity
            self.poisoned = False
        finally:
            os.close(descriptor)
            if not replaced:
                try:
                    current = temporary.lstat()
                except FileNotFoundError:
                    pass
                else:
                    if ((current.st_dev, current.st_ino) == temporary_identity
                            and _valid_receipt_file(current)):
                        temporary.unlink()

    def _check_destination(self):
        try:
            info = self.path.lstat()
        except FileNotFoundError:
            if self.receipt_identity is not None:
                refuse()
            return
        if (self.receipt_identity is None or not _valid_receipt_file(info)
                or (info.st_dev, info.st_ino) != self.receipt_identity):
            refuse()


def new_receipt(target):
    path = receipt_path(target.run_id)
    _root_directory(create=True)
    path.parent.mkdir(mode=0o700)  # Never reuse even an empty pre-existing directory.
    _sync_directory(path.parent.parent)
    descriptor = os.open(path.parent / '.lock', os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        _regular_file(path.parent / '.lock')
        os.fsync(descriptor)
        _sync_directory(path.parent)
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return path, ReceiptHandle(path, descriptor)
    except BaseException:
        os.close(descriptor)
        raise


@contextmanager
def locked_receipt(path):
    path = check_file(path)
    descriptor = os.open(path.parent / '.lock', os.O_RDWR | os.O_NOFOLLOW)
    with ReceiptHandle(path, descriptor) as stream:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            refuse()
        lock_info = _regular_file(path.parent / '.lock')
        if (lock_info.st_dev, lock_info.st_ino) != (os.fstat(descriptor).st_dev, os.fstat(descriptor).st_ino):
            refuse()
        info = _regular_file(path)
        stream.receipt_identity = (info.st_dev, info.st_ino)
        yield stream, read_receipt(path)


def _authorize_receipt(target, allowed_states):
    if os.environ.get('RUN_ISOLATED_POSTGRES_TESTS') != '1':
        refuse()
    receipt = read_receipt()
    if (receipt['run_id'] != target.run_id or receipt['password'] != target.password
            or receipt['state'] not in allowed_states
            or receipt.get('operation_nonce') != os.environ.get('PG_TEST_OPERATION_NONCE')
            or not receipt.get('operation_nonce')
            or process_identity(receipt['operator']['pid']) != receipt['operator']):
        refuse()
    return receipt


def authorize_receipt(target):
    return _authorize_receipt(target, ACTIVE)


def authorize_browser_receipt(target):
    """Offline-only lease check; does not grant existing harness capabilities."""
    receipt = _authorize_receipt(target, {"browser-integration"})
    if not re.fullmatch(r"[0-9a-f]{32}", receipt["operation_nonce"]):
        refuse()
    now = time.time()
    started = receipt.get('browser_started_at')
    expires = receipt.get('browser_expires_at')
    deadline = receipt.get('browser_monotonic_deadline')
    if (type(started) not in (int, float) or type(expires) not in (int, float)
            or type(deadline) not in (int, float)
            or not receipt['issued_at'] <= started <= now < expires
            or not 0 < expires - started <= BROWSER_MAX_SECONDS
            or expires > receipt['issued_at'] + TTL_SECONDS
            or not time.monotonic() < deadline
            or receipt.get('browser_database') != target.database('api')):
        refuse()
    return receipt


def require_operation(target, state):
    receipt = authorize_receipt(target)
    if receipt['state'] != state:
        refuse()
    return receipt


def validate_container(target, receipt, information, running=True, recovery=False, pre_start=False):
    config, host = information.get('Config', {}), information.get('HostConfig', {})
    labels, environment = config.get('Labels') or {}, config.get('Env') or []
    if not isinstance(environment, list):
        refuse()
    protected = {}
    for item in environment:
        if not isinstance(item, str) or '=' not in item:
            refuse()
        name, value = item.split('=', 1)
        if name in {'PGDATA', 'POSTGRES_USER', 'POSTGRES_DB', 'POSTGRES_PASSWORD'}:
            if name in protected:
                refuse()
            protected[name] = value
    if protected != {'PGDATA': DATA, 'POSTGRES_USER': target.role,
                     'POSTGRES_DB': target.database('api'), 'POSTGRES_PASSWORD': target.password}:
        refuse()
    networks = information.get('NetworkSettings', {}).get('Networks', {})
    state = information.get('State', {})
    expected_network = receipt['approved']['network_name']
    attachment = networks.get(expected_network) if set(networks) == {expected_network} else None
    # Docker may defer endpoint allocation until start. Only a genuinely new,
    # never-started container may report an empty runtime NetworkID.
    deferred_endpoint = (pre_start and attachment is not None
                         and attachment.get('NetworkID') == ''
                         and all(attachment.get(key) == '' for key in (
                             'EndpointID', 'IPAddress', 'Gateway', 'MacAddress')))
    ports = {'5432/tcp': [{'HostIp': '127.0.0.1', 'HostPort': '55433'}]}
    if (information.get('Id') != receipt['container_id'] or information.get('Image') != receipt['image_id']
            or information.get('Name') != '/' + target.container
            or information.get('Created') != receipt['container_created']
            or labels.get('jobtracker.test-run') != target.run_id
            or labels.get('jobtracker.receipt') != receipt['receipt_nonce']
            or labels.get('jobtracker.disposable') != 'true'
            or config.get('Cmd') != ['postgres', '-c', f'jobtracker.test_run={target.run_id}']
            or host.get('PortBindings') != ports
            or (running and information.get('NetworkSettings', {}).get('Ports') != ports
                and not (recovery and information.get('NetworkSettings', {}).get('Ports') == {'5432/tcp': []}))
            or host.get('Tmpfs') != {DATA: 'rw,nosuid,size=1g'}
            or any(mount.get('Type') != 'tmpfs' or mount.get('Destination') != DATA
                   for mount in information.get('Mounts', []))
            or any(host.get(key) for key in ('Binds', 'VolumesFrom', 'Privileged', 'CapAdd', 'Devices', 'ExtraHosts', 'Links'))
            or host.get('PidMode') or host.get('NetworkMode') != receipt['network_id']
            or (pre_start and running)
            or state.get('Status') != ('running' if running else 'created' if pre_start else 'exited')
            or state.get('Running') is not running
            or (pre_start and attachment is None)
            or (not pre_start and set(networks) not in (set(), {expected_network}))
            or (running and attachment is None)
            or (attachment is not None and attachment.get('NetworkID') != receipt['network_id']
                and not deferred_endpoint)):
        refuse()


def validate_network(receipt, information, members):
    labels = information.get('Labels') or {}
    actual_members = information.get('Containers')
    if (not isinstance(actual_members, dict)
            or any(type(key) is not str or not re.fullmatch(r'[0-9a-f]{64}', key)
                   or not isinstance(value, dict)
                   for key, value in actual_members.items())):
        refuse()
    if (information.get('Id') != receipt['network_id']
            or information.get('Name') != receipt['approved']['network_name']
            or information.get('Driver') != 'bridge' or information.get('Scope') != 'local'
            or information.get('Internal') is not False or information.get('EnableIPv6') is not False
            or information.get('Attachable') or information.get('Ingress')
            or information.get('Options') not in (
                OPTIONS,
                {
                    **OPTIONS,
                    'com.docker.network.enable_ipv4': 'true',
                    'com.docker.network.enable_ipv6': 'false',
                },
            )
            or labels.get('jobtracker.test-run') != receipt['run_id']
            or labels.get('jobtracker.receipt') != receipt['receipt_nonce']
            or labels.get('jobtracker.disposable') != 'true'
            or set(actual_members) != set(members)):
        refuse()


def verify_resources(target, receipt=None, running=True, pre_start=False):
    receipt = authorize_receipt(target) if receipt is None else receipt
    if endpoint() != receipt['docker']:
        refuse()
    context = receipt['docker']['context']
    container = json.loads(docker(['inspect', '--type=container', receipt['container_id']], context))[0]
    validate_container(target, receipt, container, running, pre_start=pre_start)
    network = json.loads(docker(['network', 'inspect', receipt['network_id']], context))[0]
    validate_network(receipt, network, [receipt['container_id']] if running else [])
    return receipt


def verify_recovery_resources(target, receipt, running):
    """Permit only the known unpublished-port failure; retain all ownership checks."""
    if endpoint() != receipt['docker']:
        refuse()
    container = json.loads(pinned_docker(['inspect', '--type=container', receipt['container_id']], receipt))[0]
    validate_container(target, receipt, container, running=running, recovery=True,
                       pre_start=container.get('State', {}).get('Status') == 'created')
    network = json.loads(pinned_docker(['network', 'inspect', receipt['network_id']], receipt))[0]
    validate_network(receipt, network, [receipt['container_id']] if running else [])
    return receipt


def reachable_port():
    """Bounded TCP probe only; successful connection is not database identity proof."""
    try:
        with socket.create_connection(('127.0.0.1', 55433), timeout=2):
            return
    except OSError:
        raise UnsafeTestTarget('Isolated test port is not reachable') from None


@contextmanager
def available_port():
    # Hold the reservation through network creation. Docker provides the final
    # atomic port check after release; any race/failure leaves a failed receipt.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as reservation:
        try:
            reservation.bind(('127.0.0.1', 55433))
        except OSError:
            raise UnsafeTestTarget('Disposable test port is occupied; refusing creation') from None
        yield
