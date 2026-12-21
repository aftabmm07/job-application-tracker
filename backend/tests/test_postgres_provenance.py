"""Offline creation/receipt tests. Docker, port binds and PostgreSQL are mocked."""
from contextlib import contextmanager
from copy import deepcopy
import json
from datetime import UTC, datetime
import os
import stat
import time
from unittest.mock import MagicMock

import pytest

from scripts import postgres_test_environment as environment
from scripts import postgres_test_provenance as provenance
from scripts.postgres_test_harness import TestTarget, UnsafeTestTarget

RUN, SECRET = '1a' * 16, '2b' * 32
CONTAINER, NETWORK, IMAGE = 'a' * 64, 'b' * 64, 'sha256:' + 'c' * 64
ENDPOINT = {'context': 'default', 'endpoint': 'unix:///var/run/docker.sock', 'daemon_id': 'synthetic-daemon'}


@pytest.fixture(autouse=True)
def block_unmocked_subprocess(monkeypatch):
    unexpected = []

    def blocked(*args, **kwargs):
        unexpected.append((args, kwargs))
        raise AssertionError('Unmocked subprocess call')

    monkeypatch.setattr(environment.subprocess, 'run', blocked)
    yield
    assert not unexpected, 'A test attempted an unmocked subprocess call'


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(provenance, 'ROOT', tmp_path)
    monkeypatch.setenv('RUN_ISOLATED_POSTGRES_TESTS', '1')
    for name in ('PG_TEST_RECEIPT', 'PG_TEST_RUN_ID', 'PG_TEST_PASSWORD', 'PG_TEST_OPERATION_NONCE'):
        monkeypatch.delenv(name, raising=False)
    target = TestTarget(RUN, SECRET)
    receipt = dict(version=1, run_id=RUN, password=SECRET, issued_at=time.time(), receipt_nonce='3d' * 16,
                   approved=provenance.approved_configuration(target), state='created', docker=ENDPOINT,
                   container_id=CONTAINER, network_id=NETWORK, image_id=IMAGE,
                   container_created=datetime.now(UTC).isoformat())
    path, stream = provenance.new_receipt(target)
    with stream:
        provenance.write_receipt(stream, receipt)
    return target, receipt, path


def container_info(target, receipt):
    ports = {'5432/tcp': [{'HostIp': '127.0.0.1', 'HostPort': '55433'}]}
    return dict(Id=CONTAINER, Image=IMAGE, Name='/' + target.container, Created=receipt['container_created'],
        Config=dict(Labels={'jobtracker.test-run': RUN, 'jobtracker.receipt': receipt['receipt_nonce'],
                            'jobtracker.disposable': 'true'},
            Env=[f'PGDATA={provenance.DATA}', f'POSTGRES_USER={target.role}',
                 f'POSTGRES_DB={target.database("api")}', f'POSTGRES_PASSWORD={SECRET}'],
            Cmd=['postgres', '-c', f'jobtracker.test_run={RUN}']),
        HostConfig=dict(PortBindings=ports, Tmpfs={provenance.DATA: 'rw,nosuid,size=1g'}, NetworkMode=NETWORK),
        Mounts=[{'Type': 'tmpfs', 'Destination': provenance.DATA}], State={'Running': True, 'Status': 'running'},
        NetworkSettings=dict(Ports=ports, Networks={receipt['approved']['network_name']: {'NetworkID': NETWORK}}))


def network_info(receipt, members=None):
    return dict(Id=NETWORK, Name=receipt['approved']['network_name'], Driver='bridge', Scope='local',
                Internal=False, EnableIPv6=False, Attachable=False, Ingress=False, Options=provenance.OPTIONS,
                Labels={'jobtracker.test-run': RUN, 'jobtracker.receipt': receipt['receipt_nonce'],
                        'jobtracker.disposable': 'true'},
                Containers={key: {} for key in (members if members is not None else [CONTAINER])})


def prestart_container_info(target, receipt):
    info = container_info(target, receipt)
    info['State'] = {'Running': False, 'Status': 'created'}
    info['NetworkSettings']['Networks'] = {
        receipt['approved']['network_name']: {
            'NetworkID': '', 'EndpointID': '', 'IPAddress': '', 'Gateway': '', 'MacAddress': '',
        },
    }
    info['NetworkSettings']['Ports'] = {'5432/tcp': []}
    return info


def test_prestart_deferred_endpoint_matches_observed_metadata(setup):
    target, receipt, _ = setup
    provenance.validate_container(target, receipt, prestart_container_info(target, receipt),
                                  running=False, pre_start=True)
    provenance.validate_network(receipt, network_info(receipt, []), [])


def test_prestart_container_with_allocated_expected_network_id_is_valid(setup):
    target, receipt, _ = setup
    info = prestart_container_info(target, receipt)
    info['NetworkSettings']['Networks'][receipt['approved']['network_name']]['NetworkID'] = NETWORK
    provenance.validate_container(target, receipt, info, running=False, pre_start=True)
    provenance.validate_network(receipt, network_info(receipt, []), [])


@pytest.mark.parametrize('defect', [
    'wrong_id', 'wrong_name', 'extra_attachment', 'running_empty_id',
    'exited_empty_id', 'invalid_status', 'wrong_host_network',
])
def test_prestart_exception_is_lifecycle_scoped(setup, defect):
    target, receipt, _ = setup
    info = prestart_container_info(target, receipt)
    attachment = info['NetworkSettings']['Networks'][receipt['approved']['network_name']]
    if defect == 'wrong_id':
        attachment['NetworkID'] = 'd' * 64
    elif defect == 'wrong_name':
        info['NetworkSettings']['Networks']['unexpected'] = info['NetworkSettings']['Networks'].pop(
            receipt['approved']['network_name'])
    elif defect == 'extra_attachment':
        info['NetworkSettings']['Networks']['unexpected'] = {'NetworkID': 'd' * 64}
    elif defect == 'running_empty_id':
        info['State'] = {'Running': True, 'Status': 'running'}
        info['NetworkSettings']['Ports'] = container_info(target, receipt)['NetworkSettings']['Ports']
    elif defect == 'exited_empty_id':
        info['State']['Status'] = 'exited'
        info['NetworkSettings']['Ports'] = container_info(target, receipt)['NetworkSettings']['Ports']
    elif defect == 'invalid_status':
        info['State']['Status'] = 'paused'
    else:
        info['HostConfig']['NetworkMode'] = 'bridge'
    with pytest.raises(UnsafeTestTarget):
        provenance.validate_container(target, receipt, info, running=defect == 'running_empty_id',
                                      pre_start=defect not in {'running_empty_id', 'exited_empty_id'})


@pytest.mark.parametrize('field', ['EndpointID', 'IPAddress', 'Gateway', 'MacAddress'])
def test_prestart_empty_network_id_requires_empty_endpoint_fields(setup, field):
    target, receipt, _ = setup
    info = prestart_container_info(target, receipt)
    info['NetworkSettings']['Networks'][receipt['approved']['network_name']][field] = 'unexpected'
    with pytest.raises(UnsafeTestTarget):
        provenance.validate_container(target, receipt, info, running=False, pre_start=True)


@pytest.mark.parametrize('defect', [
    'missing_attachment', 'missing_id', 'unexpected_member', 'running_created_status',
    'stopped_running_status', 'prestart_running',
])
def test_prestart_rejects_missing_or_inconsistent_lifecycle_metadata(setup, defect):
    target, receipt, _ = setup
    info = prestart_container_info(target, receipt)
    running, pre_start = False, True
    if defect == 'missing_attachment':
        info['NetworkSettings']['Networks'] = {}
    elif defect == 'missing_id':
        del info['NetworkSettings']['Networks'][receipt['approved']['network_name']]['NetworkID']
    elif defect == 'unexpected_member':
        with pytest.raises(UnsafeTestTarget):
            provenance.validate_network(receipt, network_info(receipt, [CONTAINER]), [])
        return
    elif defect == 'running_created_status':
        info['State']['Running'] = True
    elif defect == 'stopped_running_status':
        info['State']['Status'] = 'running'
    else:
        info = container_info(target, receipt)
        running = True
    with pytest.raises(UnsafeTestTarget):
        provenance.validate_container(target, receipt, info, running=running, pre_start=pre_start)


@pytest.mark.parametrize('metadata', ['expected_attachment', 'detached'])
def test_stopped_container_retains_strict_network_identity(setup, metadata):
    target, receipt, _ = setup
    info = container_info(target, receipt)
    info['State'] = {'Running': False, 'Status': 'exited'}
    if metadata == 'detached':
        info['NetworkSettings']['Networks'] = {}
    provenance.validate_container(target, receipt, info, running=False)
    provenance.validate_network(receipt, network_info(receipt, []), [])
    info['NetworkSettings']['Networks'] = {
        receipt['approved']['network_name']: {'NetworkID': ''},
    }
    with pytest.raises(UnsafeTestTarget):
        provenance.validate_container(target, receipt, info, running=False)


def test_private_receipt_permissions_and_no_reuse(setup):
    target, receipt, path = setup
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert provenance.read_receipt(path) == receipt
    with pytest.raises(FileExistsError):
        provenance.new_receipt(target)


@pytest.mark.parametrize('kind', ['missing', 'stale', 'future', 'permissions', 'parent_permissions', 'symlink', 'configuration', 'architecture', 'run_id'])
def test_invalid_receipt_fails_before_docker(setup, monkeypatch, kind):
    target, receipt, path = setup
    docker = MagicMock(side_effect=AssertionError('Docker must not run'))
    monkeypatch.setattr(provenance, 'docker', docker)
    if kind == 'missing':
        path.unlink()
    elif kind == 'permissions':
        path.chmod(0o644)
    elif kind == 'parent_permissions':
        path.parent.chmod(0o755)
    elif kind == 'symlink':
        original = path.with_name('original.json')
        path.rename(original)
        path.symlink_to(original)
    else:
        if kind == 'stale':
            receipt['issued_at'] -= provenance.TTL_SECONDS + 1
        elif kind == 'future':
            receipt['issued_at'] += 60
        elif kind == 'configuration':
            receipt['approved']['port'] = 5432
        elif kind == 'architecture':
            receipt['approved'].pop('network_architecture')
        else:
            receipt['run_id'] = '4e' * 16
        path.write_text(json.dumps(receipt))
    with pytest.raises((UnsafeTestTarget, FileNotFoundError)):
        provenance.read_receipt(path)
    docker.assert_not_called()


@pytest.mark.parametrize('state', ['provisioned', 'consumed', 'failed', 'creating', 'provisioning'])
def test_reused_or_interrupted_receipt_cannot_provision(setup, monkeypatch, state):
    target, receipt, path = setup
    receipt['state'] = state
    path.write_text(json.dumps(receipt))
    verify = MagicMock(side_effect=AssertionError('No external operation allowed'))
    monkeypatch.setattr(environment, 'verify_resources', verify)
    with pytest.raises(UnsafeTestTarget):
        environment.operate('provision', path)
    verify.assert_not_called()


def test_concurrent_operation_receipt_lock(setup):
    target, receipt, path = setup
    with provenance.locked_receipt(path):
        with pytest.raises(UnsafeTestTarget):
            with provenance.locked_receipt(path):
                pytest.fail('Must not acquire an already held operation lease')


@pytest.mark.parametrize('kind', ['endpoint', 'context', 'daemon', 'container_id', 'image', 'network', 'mount', 'port', 'name', 'extra_member', 'internal', 'default_network', 'bind', 'unpublished_port', 'network_owner', 'network_options', 'ipv6', 'stopped_extra_network', 'stopped_wrong_network_id'])
def test_live_identity_or_resources_mismatch_refused(setup, monkeypatch, kind):
    target, receipt, path = setup
    actual_endpoint = dict(ENDPOINT)
    container = container_info(target, receipt)
    network = deepcopy(network_info(receipt))
    if kind in {'endpoint', 'context'}:
        actual_endpoint[kind] = 'unexpected'
    elif kind == 'daemon':
        actual_endpoint['daemon_id'] = 'other'
    elif kind == 'container_id':
        container['Id'] = 'd' * 64
    elif kind == 'image':
        container['Image'] = 'sha256:' + 'd' * 64
    elif kind == 'network':
        container['NetworkSettings']['Networks']['project-default'] = {'NetworkID': 'other'}
    elif kind == 'mount':
        container['Mounts'].append({'Type': 'volume', 'Destination': '/existing'})
    elif kind == 'port':
        container['HostConfig']['PortBindings'] = {'5432/tcp': [{'HostIp': '0.0.0.0', 'HostPort': '5432'}]}
    elif kind == 'unpublished_port':
        container['NetworkSettings']['Ports'] = {'5432/tcp': []}
    elif kind == 'name':
        container['Name'] = '/job-tracker-db'
    elif kind == 'extra_member':
        network['Containers']['d' * 64] = {}
    elif kind == 'internal':
        network['Internal'] = True
    elif kind == 'network_owner':
        network['Labels'].pop('jobtracker.disposable')
    elif kind == 'network_options':
        network['Options'] = {**provenance.OPTIONS, 'com.docker.network.bridge.enable_icc': 'true'}
    elif kind == 'ipv6':
        network['EnableIPv6'] = True
    elif kind == 'stopped_extra_network':
        container['State']['Running'] = False
        container['State']['Status'] = 'exited'
        container['NetworkSettings']['Networks']['unexpected'] = {'NetworkID': 'other'}
    elif kind == 'stopped_wrong_network_id':
        container['State']['Running'] = False
        container['State']['Status'] = 'exited'
        container['NetworkSettings']['Networks'][receipt['approved']['network_name']]['NetworkID'] = 'other'
    elif kind == 'default_network':
        container['HostConfig']['NetworkMode'] = 'bridge'
    else:
        container['HostConfig']['Binds'] = ['postgres_data:/var/lib/postgresql/data']
    monkeypatch.setattr(provenance, 'endpoint', lambda: actual_endpoint)
    calls = []
    def docker(args, *unused):
        calls.append(args)
        assert args[0] in {'inspect', 'network'}
        return json.dumps([network if args[0] == 'network' else container])
    monkeypatch.setattr(provenance, 'docker', docker)
    with pytest.raises(UnsafeTestTarget):
        provenance.verify_resources(target, receipt, running=not kind.startswith('stopped_'))
    assert not any('stop' in call or 'rm' in call for call in calls)


def test_matching_resources_verify_without_mutation(setup, monkeypatch):
    target, receipt, path = setup
    monkeypatch.setattr(provenance, 'endpoint', lambda: ENDPOINT)
    docker = MagicMock(side_effect=[json.dumps([container_info(target, receipt)]), json.dumps([network_info(receipt)])])
    monkeypatch.setattr(provenance, 'docker', docker)
    assert provenance.verify_resources(target, receipt) == receipt
    assert [call.args[0][0] for call in docker.call_args_list] == ['inspect', 'network']


def test_failed_provision_is_terminal_and_does_not_cleanup(setup, monkeypatch):
    target, receipt, path = setup
    monkeypatch.setattr(environment, 'verify_resources', lambda *args: receipt)
    monkeypatch.setattr(environment, 'provision', MagicMock(side_effect=RuntimeError('synthetic failure')))
    cleanup = MagicMock(side_effect=AssertionError('No automatic cleanup'))
    monkeypatch.setattr(environment, 'cleanup', cleanup)
    with pytest.raises(UnsafeTestTarget):
        environment.operate('provision', path)
    assert provenance.read_receipt(path)['state'] == 'failed'
    with pytest.raises(UnsafeTestTarget):
        environment.operate('cleanup', path)
    cleanup.assert_not_called()


def test_receipt_lease_requires_current_process_and_nonce(setup, monkeypatch):
    target, receipt, path = setup
    monkeypatch.setenv('PG_TEST_RECEIPT', str(path))
    with pytest.raises(UnsafeTestTarget):
        provenance.authorize_receipt(target)
    receipt.update(state='testing', operation_nonce='lease-nonce', operator=provenance.process_identity())
    path.write_text(json.dumps(receipt))
    monkeypatch.setenv('PG_TEST_OPERATION_NONCE', 'wrong-nonce')
    with pytest.raises(UnsafeTestTarget):
        provenance.authorize_receipt(target)
    monkeypatch.setenv('PG_TEST_OPERATION_NONCE', 'lease-nonce')
    assert provenance.authorize_receipt(target) == receipt
    receipt['operator']['start_ticks'] = '0'
    path.write_text(json.dumps(receipt))
    with pytest.raises(UnsafeTestTarget):
        provenance.authorize_receipt(target)


@pytest.mark.parametrize('failure', ['name', 'network_name', 'port', 'docker', 'image', 'run'])
def test_creation_collision_or_failure_never_adopts_or_cleans(tmp_path, monkeypatch, failure):
    monkeypatch.setattr(provenance, 'ROOT', tmp_path)
    monkeypatch.setenv('RUN_ISOLATED_POSTGRES_TESTS', '1')
    for name in ('PG_TEST_RECEIPT', 'PG_TEST_RUN_ID', 'PG_TEST_PASSWORD', 'PG_TEST_OPERATION_NONCE'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(environment.secrets, 'token_hex', lambda count: RUN if count == 16 else SECRET)
    monkeypatch.setattr(environment, 'endpoint', lambda: ENDPOINT)
    target = TestTarget(RUN, SECRET)
    seen = []

    @contextmanager
    def port():
        if failure == 'port':
            raise UnsafeTestTarget('occupied')
        yield

    def docker(args, *unused):
        seen.append(args)
        if failure == 'docker':
            raise UnsafeTestTarget('Docker unavailable')
        if args[:2] == ['container', 'ls']:
            return target.container if failure == 'name' else ''
        if args[:2] == ['network', 'ls']:
            return target.container + '-net' if failure == 'network_name' else ''
        if args[:2] == ['image', 'inspect']:
            volumes = {'/unexpected': {}} if failure == 'image' else {provenance.DATA: {}}
            return json.dumps([{'Id': IMAGE, 'Config': {'Volumes': volumes, 'Env': [f'PGDATA={provenance.DATA}']}}])
        if args[:2] == ['network', 'create']:
            return NETWORK
        if args[:2] == ['network', 'inspect']:
            receipt = json.loads(provenance.receipt_path(RUN).read_text())
            return json.dumps([network_info(receipt, [])])
        if args[0] == 'create':
            raise UnsafeTestTarget('Docker refused startup; possible port race')
        raise AssertionError('Unexpected Docker operation')

    monkeypatch.setattr(environment, 'available_port', port)
    monkeypatch.setattr(environment, 'docker', docker)
    monkeypatch.setattr(environment, 'docker_mutation', lambda args, receipt, transport_environment=None: docker(args, receipt['docker']['context'], transport_environment))
    with pytest.raises(UnsafeTestTarget):
        environment.create()
    receipt = provenance.read_receipt(provenance.receipt_path(RUN))
    assert receipt['state'] == 'failed'
    assert 'container_id' not in receipt
    assert not any(args[0] in {'stop', 'rm'} or args[:2] == ['network', 'rm'] for args in seen)
    if failure != 'run':
        assert not any(args[:2] == ['network', 'create'] for args in seen)


def test_docker_endpoint_overrides_refused_without_subprocess(monkeypatch):
    monkeypatch.setenv('DOCKER_HOST', 'ssh://existing-host')
    run = MagicMock(side_effect=AssertionError('Subprocess forbidden'))
    monkeypatch.setattr(provenance.subprocess, 'run', run)
    with pytest.raises(UnsafeTestTarget):
        provenance.docker(['info'])
    run.assert_not_called()


def test_remote_context_refused(monkeypatch):
    docker = MagicMock(side_effect=['remote', json.dumps([{'Endpoints': {'docker': {'Host': 'tcp://remote:2376'}}}])])
    monkeypatch.setattr(provenance, 'docker', docker)
    with pytest.raises(UnsafeTestTarget):
        provenance.endpoint()
    assert docker.call_count == 2


def test_busy_local_port_does_not_create_socket_listener(monkeypatch):
    reservation = MagicMock()
    reservation.__enter__.return_value.bind.side_effect = OSError('Address already in use')
    monkeypatch.setattr(provenance.socket, 'socket', lambda *args: reservation)
    with pytest.raises(UnsafeTestTarget):
        with provenance.available_port():
            pytest.fail('Occupied port must not be accepted')
    reservation.__enter__.return_value.listen.assert_not_called()


def test_cleanup_uses_receipt_ids_and_checks_empty_network(setup, monkeypatch):
    target, receipt, path = setup
    monkeypatch.setattr(environment, 'require_operation', lambda *args: receipt)
    monkeypatch.setattr(environment, 'verify_resources', lambda *args, **kwargs: receipt)
    engine = MagicMock()
    monkeypatch.setattr(TestTarget, 'engine', lambda *args: engine)
    docker = MagicMock(side_effect=['', json.dumps([network_info(receipt, [])]), ''])
    monkeypatch.setattr(environment, 'pinned_docker', docker)
    mutation = MagicMock(return_value='')
    monkeypatch.setattr(environment, 'docker_mutation', mutation)
    environment.cleanup(target)
    assert [call.args[0] for call in mutation.call_args_list] == [
        ['stop', '--timeout=10', CONTAINER], ['rm', CONTAINER], ['network', 'rm', NETWORK]]
    assert [call.args[0] for call in docker.call_args_list] == [
        ['container', 'ls', '--all', '--no-trunc', '--format', '{{.ID}}'],
        ['network', 'inspect', NETWORK], ['network', 'ls', '--no-trunc', '--format', '{{.ID}}'],
    ]


def test_cleanup_inventory_failure_never_removes_network(setup, monkeypatch):
    target, receipt, path = setup
    monkeypatch.setattr(environment, 'require_operation', lambda *args: receipt)
    monkeypatch.setattr(environment, 'verify_resources', lambda *args, **kwargs: receipt)
    monkeypatch.setattr(TestTarget, 'engine', lambda *args: MagicMock())
    monkeypatch.setattr(environment, 'pinned_docker', MagicMock(
        side_effect=UnsafeTestTarget('synthetic inventory unavailable')))
    mutations = MagicMock(return_value='')
    monkeypatch.setattr(environment, 'docker_mutation', mutations)
    with pytest.raises(UnsafeTestTarget):
        environment.cleanup(target)
    assert [call.args[0] for call in mutations.call_args_list] == [
        ['stop', '--timeout=10', CONTAINER], ['rm', CONTAINER],
    ]


def test_cleanup_cannot_stop_on_failed_provenance(setup, monkeypatch):
    target, receipt, path = setup
    monkeypatch.setattr(environment, 'require_operation', lambda *args: receipt)
    monkeypatch.setattr(environment, 'verify_resources', MagicMock(side_effect=UnsafeTestTarget('mismatch')))
    docker = MagicMock(side_effect=AssertionError('No destructive action allowed'))
    monkeypatch.setattr(environment, 'docker', docker)
    monkeypatch.setattr(environment, 'docker_mutation', lambda args, receipt, transport_environment=None: docker(args, receipt['docker']['context'], transport_environment))
    with pytest.raises(UnsafeTestTarget):
        environment.cleanup(target)
    docker.assert_not_called()


def test_successful_creation_receipt_is_persisted_before_start(tmp_path, monkeypatch):
    monkeypatch.setattr(provenance, 'ROOT', tmp_path)
    monkeypatch.setenv('RUN_ISOLATED_POSTGRES_TESTS', '1')
    for name in ('PG_TEST_RECEIPT', 'PG_TEST_RUN_ID', 'PG_TEST_PASSWORD', 'PG_TEST_OPERATION_NONCE'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(environment.secrets, 'token_hex', lambda count: RUN if count == 16 else SECRET)
    monkeypatch.setattr(environment, 'endpoint', lambda: ENDPOINT)
    @contextmanager
    def port():
        yield
    monkeypatch.setattr(environment, 'available_port', port)
    monkeypatch.setattr(environment, 'reachable_port', lambda: None)
    verified = []
    monkeypatch.setattr(environment, 'verify_resources', lambda *args, **kwargs: verified.append(
        (kwargs.get('running', True), kwargs.get('pre_start', False))))
    seen = []
    def docker(args, *unused):
        seen.append(args)
        receipt = json.loads(provenance.receipt_path(RUN).read_text())
        if args[:2] in (['container', 'ls'], ['network', 'ls']):
            return ''
        if args[:2] == ['image', 'inspect']:
            return json.dumps([{'Id': IMAGE, 'Config': {'Volumes': {provenance.DATA: {}}, 'Env': [f'PGDATA={provenance.DATA}']}}])
        if args[:2] == ['network', 'create']:
            return NETWORK
        if args[:2] == ['network', 'inspect']:
            return json.dumps([network_info(receipt, [])])
        if args[0] == 'create':
            return CONTAINER
        if args[:2] == ['inspect', '--type=container']:
            assert receipt['container_id'] == CONTAINER  # Saved before first metadata read.
            return json.dumps([{'Created': datetime.now(UTC).isoformat()}])
        if args[0] == 'start':
            assert receipt['container_id'] == CONTAINER
            assert receipt['state'] == 'creating'
            assert args == ['start', CONTAINER]
            return CONTAINER
        if args[:2] == ['inspect', '--format']:
            return 'healthy'
        raise AssertionError('Unexpected command')
    monkeypatch.setattr(environment, 'docker', docker)
    monkeypatch.setattr(environment, 'docker_mutation', lambda args, receipt, transport_environment=None: docker(args, receipt['docker']['context'], transport_environment))
    path = environment.create()
    receipt = provenance.read_receipt(path)
    assert receipt['state'] == 'created'
    assert receipt['container_id'] == CONTAINER
    assert verified == [(False, True), (True, False)]
    assert not any(args[0] in {'stop', 'rm'} for args in seen)
    network_creates = [
        args for args in seen
        if args[:2] == ['network', 'create']
        ]
    assert len(network_creates) == 1
    assert '--internal' not in network_creates[0]
    assert network_creates[0] == [
        'network', 'create', '--driver', 'bridge',
        '--label', f'jobtracker.test-run={RUN}',
        '--label', f'jobtracker.receipt={receipt["receipt_nonce"]}',
        '--label', 'jobtracker.disposable=true',
        '--opt', 'com.docker.network.bridge.enable_icc=false',
        '--opt', 'com.docker.network.bridge.host_binding_ipv4=127.0.0.1',
        receipt['approved']['network_name'],
    ]
    # A repeated create with the same generated run must fail before any Docker call.
    before = len(seen)
    with pytest.raises(FileExistsError):
        environment.create()
    assert len(seen) == before


def test_host_reachability_failure_is_sanitized(monkeypatch):
    probe = MagicMock(side_effect=OSError('synthetic sensitive transport detail'))
    monkeypatch.setattr(provenance.socket, 'create_connection', probe)
    with pytest.raises(UnsafeTestTarget, match='not reachable') as failure:
        provenance.reachable_port()
    assert 'synthetic sensitive' not in str(failure.value)
    assert probe.call_args.args == (('127.0.0.1', 55433),)
    assert probe.call_args.kwargs == {'timeout': 2}


@pytest.mark.parametrize('stage', [
    'NETWORK_CREATE', 'CONTAINER_CREATE', 'CONTAINER_METADATA', 'STARTUP', 'HEALTH',
    'RUNTIME_BINDING', 'REACHABILITY',
])
def test_creation_failure_records_only_fixed_stage(tmp_path, monkeypatch, capsys, stage):
    monkeypatch.setattr(provenance, 'ROOT', tmp_path)
    monkeypatch.setenv('RUN_ISOLATED_POSTGRES_TESTS', '1')
    for key in ('PG_TEST_RECEIPT', 'PG_TEST_RUN_ID', 'PG_TEST_PASSWORD', 'PG_TEST_OPERATION_NONCE'):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(environment.secrets, 'token_hex', lambda count: RUN if count == 16 else SECRET)
    monkeypatch.setattr(environment, 'endpoint', lambda: ENDPOINT)
    @contextmanager
    def port():
        yield
    monkeypatch.setattr(environment, 'available_port', port)
    def verify(_target, _receipt, running=True, pre_start=False):
        if running and stage == 'RUNTIME_BINDING':
            raise UnsafeTestTarget(SECRET)
    monkeypatch.setattr(environment, 'verify_resources', verify)
    def reach():
        if stage == 'REACHABILITY':
            raise UnsafeTestTarget(SECRET)
    monkeypatch.setattr(environment, 'reachable_port', reach)
    calls = []
    def docker(args, *unused):
        calls.append(args)
        if args[:2] in (['container', 'ls'], ['network', 'ls']):
            return ''
        if args[:2] == ['image', 'inspect']:
            return json.dumps([{'Id': IMAGE, 'Config': {'Volumes': {provenance.DATA: {}},
                                                       'Env': [f'PGDATA={provenance.DATA}']}}])
        if args[:2] == ['network', 'create']:
            return NETWORK
        if args[:2] == ['network', 'inspect']:
            receipt = provenance.read_receipt(provenance.receipt_path(RUN))
            return json.dumps([network_info(receipt, [])])
        if args[0] == 'create':
            return CONTAINER
        if args[:2] == ['inspect', '--type=container']:
            if stage == 'CONTAINER_METADATA':
                assert provenance.read_receipt(provenance.receipt_path(RUN))['container_id'] == CONTAINER
                raise UnsafeTestTarget('synthetic sensitive inspection failure')
            return json.dumps([{'Created': datetime.now(UTC).isoformat()}])
        if args[:2] == ['inspect', '--format']:
            return 'unhealthy' if stage == 'HEALTH' else 'healthy'
        if args[0] == 'start':
            return CONTAINER
        raise AssertionError('Unexpected Docker operation')
    def mutate(args, receipt, transport_environment=None):
        if (stage == 'NETWORK_CREATE' and args[:2] == ['network', 'create']) or (
            stage == 'CONTAINER_CREATE' and args[0] == 'create') or (
            stage == 'STARTUP' and args[0] == 'start'
        ):
            raise UnsafeTestTarget(SECRET)
        return docker(args)
    monkeypatch.setattr(environment, 'docker', docker)
    monkeypatch.setattr(environment, 'docker_mutation', mutate)
    with pytest.raises(UnsafeTestTarget):
        environment.create()
    receipt = provenance.read_receipt(provenance.receipt_path(RUN))
    output = capsys.readouterr()
    expected_stage = 'CONTAINER_CREATE' if stage == 'CONTAINER_METADATA' else stage
    assert receipt['state'] == 'failed' and receipt['failure_code'] == expected_stage
    assert f'Creation failed [{expected_stage}]' in output.err
    if stage == 'CONTAINER_METADATA':
        assert receipt['container_id'] == CONTAINER
        assert not any(args[0] == 'start' for args in calls)
    assert SECRET not in output.out + output.err
    assert not any(args[0] in {'stop', 'rm'} or args[:2] == ['network', 'rm'] for args in calls)


def recovery_transport(monkeypatch, target, receipt, *, extra_member=False, wrong_owner=False,
                       fail_step=None):
    state = {'running': True, 'created': False, 'container': True, 'network': True, 'daemon_ok': True,
             'network_inspections': 0}
    calls = []
    unexpected = []
    def endpoint():
        return ENDPOINT if state['daemon_ok'] else {**ENDPOINT, 'daemon_id': 'other'}
    monkeypatch.setattr(provenance, 'endpoint', endpoint)
    monkeypatch.setattr(environment, 'endpoint', endpoint)

    def docker(args, *unused):
        calls.append(args)
        if args[:2] == ['inspect', '--type=container']:
            assert state['container']
            info = prestart_container_info(target, receipt) if state['created'] else container_info(target, receipt)
            info['State']['Running'] = state['running']
            info['State']['Status'] = ('created' if state['created'] else
                                       'running' if state['running'] else 'exited')
            if state['running']:
                info['NetworkSettings']['Ports'] = {'5432/tcp': []}
            if wrong_owner:
                info['Config']['Labels']['jobtracker.receipt'] = 'wrong'
            return json.dumps([info])
        if args[:2] == ['network', 'inspect']:
            state['network_inspections'] += 1
            assert state['network']
            members = [CONTAINER] if state['running'] and state['container'] else []
            late_threshold = 3 if not state['container'] else 4
            if extra_member or (fail_step == 'late_member' and
                                state['network_inspections'] >= late_threshold):
                members.append('d' * 64)
            return json.dumps([network_info(receipt, members)])
        if args[:2] == ['container', 'ls']:
            return (CONTAINER if '--no-trunc' in args else target.container) if state['container'] else ''
        if args[:2] == ['network', 'ls']:
            if fail_step == 'final_inventory' and not state['network']:
                raise UnsafeTestTarget('synthetic sensitive inventory output')
            return NETWORK if state['network'] else ''
        unexpected.append(args)
        raise AssertionError('Unexpected read operation')

    def mutate(args, _receipt, _environment=None):
        calls.append(args)
        if (fail_step == 'container_rm' and args[0] == 'rm') or (
            fail_step == 'network_rm' and args[:2] == ['network', 'rm']
        ):
            raise UnsafeTestTarget('synthetic sensitive subprocess output')
        if args[0] == 'stop':
            state['running'] = False
            if fail_step == 'daemon_after_stop':
                state['daemon_ok'] = False
        elif args[0] == 'rm':
            state['container'] = False
        elif args[:2] == ['network', 'rm']:
            state['network'] = False
        else:
            unexpected.append(args)
            raise AssertionError('Unexpected mutation')
        return ''

    monkeypatch.setattr(environment, 'docker', docker)
    monkeypatch.setattr(provenance, 'docker', docker)
    def pinned(args, _receipt):
        if endpoint() != ENDPOINT:
            raise UnsafeTestTarget('synthetic daemon identity changed')
        return docker(args)
    monkeypatch.setattr(environment, 'pinned_docker', pinned)
    monkeypatch.setattr(provenance, 'pinned_docker', pinned)
    monkeypatch.setattr(environment, 'docker_mutation', mutate)
    state['unexpected'] = unexpected
    return state, calls


@pytest.mark.parametrize('lifecycle', ['running', 'exited', 'created'])
def test_failed_recovery_is_scoped_and_scrubs_password(setup, monkeypatch, lifecycle):
    target, receipt, path = setup
    receipt['state'] = 'failed'
    path.write_text(json.dumps(receipt))
    state, calls = recovery_transport(monkeypatch, target, receipt)
    state['running'] = lifecycle == 'running'
    state['created'] = lifecycle == 'created'
    environment.recover_failed(path)
    recovered = json.loads(path.read_text())
    assert recovered['state'] == 'recovered' and recovered['password'] == ''
    assert recovered['operation_nonce'] is None
    assert not state['container'] and not state['network']
    expected = ([['stop', '--timeout=10', CONTAINER]] if lifecycle == 'running' else []) + [
        ['rm', CONTAINER], ['network', 'rm', NETWORK]]
    assert [args for args in calls if args[0] in {'stop', 'rm'} or args[:2] == ['network', 'rm']] == expected
    with pytest.raises(UnsafeTestTarget):
        environment.operate('provision', path)


def test_failed_recovery_removes_recorded_empty_network_only(setup, monkeypatch):
    target, receipt, path = setup
    receipt['state'] = 'failed'
    receipt['failure_code'] = 'NETWORK_CREATE'
    receipt.pop('container_id')
    receipt.pop('container_created')
    path.write_text(json.dumps(receipt))
    state, calls = recovery_transport(monkeypatch, target, receipt)
    state['container'] = False
    state['running'] = False
    environment.recover_failed(path)
    assert json.loads(path.read_text())['state'] == 'recovered'
    assert [args for args in calls if args[:2] == ['network', 'rm']] == [['network', 'rm', NETWORK]]
    assert not any(args[0] in {'stop', 'rm'} for args in calls)


@pytest.mark.parametrize('defect', [
    'missing_network_id', 'missing_container_created', 'name_only', 'wrong_owner',
    'extra_member', 'expired', 'interrupted', 'daemon',
])
def test_failed_recovery_refuses_ambiguous_provenance(setup, monkeypatch, defect):
    target, receipt, path = setup
    receipt['state'] = 'failed'
    state, calls = recovery_transport(monkeypatch, target, receipt,
                                      extra_member=defect == 'extra_member',
                                      wrong_owner=defect == 'wrong_owner')
    if defect == 'missing_network_id':
        receipt.pop('network_id')
    elif defect == 'missing_container_created':
        receipt.pop('container_created')
    elif defect == 'name_only':
        receipt.pop('container_id')
        receipt['failure_code'] = 'NETWORK_CREATE'
    elif defect == 'expired':
        receipt['issued_at'] -= provenance.TTL_SECONDS + 1
    elif defect == 'interrupted':
        receipt['operation_nonce'] = 'existing-lease'
    elif defect == 'daemon':
        monkeypatch.setattr(environment, 'endpoint', lambda: {**ENDPOINT, 'daemon_id': 'other'})
    path.write_text(json.dumps(receipt))
    with pytest.raises(UnsafeTestTarget):
        environment.recover_failed(path)
    assert state['container'] and state['network']
    assert not any(args[0] in {'stop', 'rm'} or args[:2] == ['network', 'rm'] for args in calls)


def test_interrupted_recovery_retains_lease_and_evidence(setup, monkeypatch):
    target, receipt, path = setup
    receipt['state'] = 'failed'
    path.write_text(json.dumps(receipt))
    _, calls = recovery_transport(monkeypatch, target, receipt)
    def fail_stop(args, _receipt, _environment=None):
        calls.append(args)
        raise UnsafeTestTarget('synthetic sensitive subprocess output')
    monkeypatch.setattr(environment, 'docker_mutation', fail_stop)
    with pytest.raises(UnsafeTestTarget, match='Recovery interrupted') as failure:
        environment.recover_failed(path)
    assert 'synthetic sensitive' not in str(failure.value)
    interrupted = provenance.read_receipt(path)
    assert interrupted['state'] == 'recovering'
    assert interrupted['recovery_failure_code'] == 'RECOVERY_INTERRUPTED'
    assert interrupted['operation_nonce']
    with pytest.raises(UnsafeTestTarget):
        environment.recover_failed(path)


@pytest.mark.parametrize('step', [
    'container_rm', 'network_rm', 'final_inventory', 'daemon_after_stop', 'late_member',
])
def test_recovery_failure_injection_preserves_original_evidence(setup, monkeypatch, step):
    target, receipt, path = setup
    receipt.update(state='failed', failure_code='RUNTIME_BINDING')
    path.write_text(json.dumps(receipt))
    state, calls = recovery_transport(monkeypatch, target, receipt, fail_step=step)
    with pytest.raises(environment.RecoveryInterrupted) as failure:
        environment.recover_failed(path)
    assert SECRET not in str(failure.value)
    interrupted = provenance.read_receipt(path)
    assert interrupted['failure_code'] == 'RUNTIME_BINDING'
    assert interrupted['recovery_failure_code'] == 'RECOVERY_INTERRUPTED'
    assert interrupted['state'] == 'recovering' and interrupted['operation_nonce']
    assert interrupted['recovery_step'] in {'verified', 'stopped', 'container_removed'}
    mutations = [args for args in calls if args[0] in {'stop', 'rm'} or args[:2] == ['network', 'rm']]
    expected = {
        'container_rm': [['stop', '--timeout=10', CONTAINER], ['rm', CONTAINER]],
        'daemon_after_stop': [['stop', '--timeout=10', CONTAINER]],
        'late_member': [['stop', '--timeout=10', CONTAINER], ['rm', CONTAINER]],
        'network_rm': [['stop', '--timeout=10', CONTAINER], ['rm', CONTAINER], ['network', 'rm', NETWORK]],
        'final_inventory': [['stop', '--timeout=10', CONTAINER], ['rm', CONTAINER], ['network', 'rm', NETWORK]],
    }
    assert mutations == expected[step]
    with pytest.raises(UnsafeTestTarget):
        environment.recover_failed(path)


@pytest.mark.parametrize('case,expected_exit,code', [
    ('missing_operation_approval', 2, ''),
    ('missing_recovery_approval', 1, 'RECOVERY_REFUSED'),
    ('refused', 1, 'RECOVERY_REFUSED'),
    ('interrupted', 1, 'RECOVERY_INTERRUPTED'),
    ('success', 0, ''),
])
def test_recovery_cli_codes_and_sanitized_output(monkeypatch, capsys, case, expected_exit, code):
    args = ['postgres_test_environment', 'recover', '--receipt', '/tmp/synthetic-receipt']
    if case != 'missing_operation_approval':
        args.append('--approve-isolated-operation')
    if case not in {'missing_operation_approval', 'missing_recovery_approval'}:
        args.append('--approve-failed-recovery')
    monkeypatch.setattr(environment.sys, 'argv', args)
    recover = MagicMock()
    if case == 'refused':
        recover.side_effect = UnsafeTestTarget('synthetic sensitive subprocess output')
    elif case == 'interrupted':
        recover.side_effect = environment.RecoveryInterrupted('synthetic sensitive subprocess output')
    monkeypatch.setattr(environment, 'recover_failed', recover)
    if expected_exit:
        with pytest.raises(SystemExit) as stopped:
            environment.main()
        assert stopped.value.code == expected_exit
    else:
        environment.main()
    output = capsys.readouterr()
    assert code in output.err
    assert all(value not in output.out + output.err for value in (
        SECRET, '3d' * 16, 'postgresql+psycopg://', 'synthetic sensitive',
    ))
    assert recover.call_count == (0 if case.startswith('missing_') else 1)


def test_provision_cannot_connect_before_receipt_resources_verified(setup, monkeypatch):
    target, receipt, path = setup
    verify = MagicMock(side_effect=UnsafeTestTarget('wrong endpoint or mounts'))
    monkeypatch.setattr(environment, 'verify_resources', verify)
    connect = MagicMock(side_effect=AssertionError('No database access permitted'))
    monkeypatch.setattr(TestTarget, 'engine', connect)
    with pytest.raises(UnsafeTestTarget):
        environment.operate('provision', path)
    connect.assert_not_called()
    assert provenance.read_receipt(path)['state'] == 'failed'


def test_no_opt_in_means_no_docker_even_with_valid_receipt(setup, monkeypatch):
    target, receipt, path = setup
    monkeypatch.setenv('RUN_ISOLATED_POSTGRES_TESTS', '0')
    verify = MagicMock(side_effect=AssertionError('No Docker allowed'))
    monkeypatch.setattr(environment, 'verify_resources', verify)
    with pytest.raises(UnsafeTestTarget):
        environment.operate('provision', path)
    verify.assert_not_called()
    assert provenance.read_receipt(path)['state'] == 'created'


def test_cleanup_requires_its_own_operation_lease(setup, monkeypatch):
    target, receipt, path = setup
    receipt.update(state='testing', operation_nonce='nonce', operator=provenance.process_identity())
    path.write_text(json.dumps(receipt))
    monkeypatch.setenv('PG_TEST_RECEIPT', str(path))
    monkeypatch.setenv('PG_TEST_OPERATION_NONCE', 'nonce')
    verify = MagicMock(side_effect=AssertionError('Must reject before any Docker call'))
    monkeypatch.setattr(environment, 'verify_resources', verify)
    with pytest.raises(UnsafeTestTarget):
        environment.cleanup(target)
    verify.assert_not_called()


def test_read_receipt_registers_secret_even_if_receipt_later_unavailable(setup):
    target, receipt, path = setup
    provenance.read_receipt(path)
    path.unlink()
    from scripts.postgres_test_reporting import redact
    assert SECRET not in redact('prefix' + SECRET + 'suffix')


@pytest.mark.parametrize('kind', ['context', 'endpoint', 'daemon_id', 'pinned_daemon'])
def test_mutation_rechecks_endpoint_and_refuses_changes(setup, monkeypatch, kind):
    target, receipt, path = setup
    actual = dict(ENDPOINT)
    if kind != 'pinned_daemon':
        actual[kind] = 'unexpected'
    monkeypatch.setattr(provenance, 'endpoint', lambda: actual)
    transport = MagicMock(return_value='unexpected-daemon')
    monkeypatch.setattr(provenance, 'docker', transport)
    with pytest.raises(UnsafeTestTarget):
        provenance.docker_mutation(['start', CONTAINER], receipt)
    assert not any(call.args[0][0] == 'start' for call in transport.call_args_list)


def test_mutation_uses_pinned_unix_endpoint_not_context(setup, monkeypatch):
    target, receipt, path = setup
    monkeypatch.setattr(provenance, 'endpoint', lambda: ENDPOINT)
    transport = MagicMock(side_effect=[ENDPOINT['daemon_id'], CONTAINER])
    monkeypatch.setattr(provenance, 'docker', transport)
    assert provenance.docker_mutation(['start', CONTAINER], receipt) == CONTAINER
    assert all(call.kwargs.get('address') == ENDPOINT['endpoint'] for call in transport.call_args_list)
    assert all('context' not in call.kwargs for call in transport.call_args_list)


def test_docker_transport_pins_host_argument_without_context(monkeypatch):
    for name in ('DOCKER_HOST', 'DOCKER_CONTEXT', 'DOCKER_TLS_VERIFY', 'DOCKER_CERT_PATH'):
        monkeypatch.delenv(name, raising=False)
    run = MagicMock(return_value=MagicMock(stdout='synthetic-daemon'))
    monkeypatch.setattr(provenance.subprocess, 'run', run)
    provenance.docker(['info'], address=ENDPOINT['endpoint'])
    assert run.call_args.args[0] == ['docker', '--host', ENDPOINT['endpoint'], 'info']


def test_failed_creation_reports_only_private_receipt_locator(setup, monkeypatch, capsys):
    target, receipt, path = setup
    monkeypatch.setattr(provenance, 'ROOT', path.parent / 'recovery-root')
    provenance.ROOT.mkdir()
    monkeypatch.setattr(environment.secrets, 'token_hex', lambda count: RUN if count == 16 else SECRET)
    monkeypatch.setattr(environment, 'endpoint', MagicMock(side_effect=UnsafeTestTarget(SECRET)))
    with pytest.raises(UnsafeTestTarget):
        environment.create()
    output = capsys.readouterr()
    assert 'private recovery receipt:' in output.err
    assert str(provenance.receipt_path(RUN)) in output.err
    assert SECRET not in output.err + output.out


def test_actual_runner_uses_sanitized_pytest_environment(setup, monkeypatch):
    target, receipt, path = setup
    monkeypatch.setattr(environment, 'require_operation', lambda *args: receipt)
    monkeypatch.setenv('PYTEST_PLUGINS', 'unapproved_reporter')
    monkeypatch.setenv('PYTEST_DEBUG', '1')
    monkeypatch.setenv('PYTEST_ADDOPTS', '--debug --log-file=unsafe.log')
    run = MagicMock(return_value=MagicMock(stdout='', stderr='', returncode=3))
    monkeypatch.setattr(environment.subprocess, 'run', run)
    assert environment.run_tests(target) == 3
    assert 'addopts=' in run.call_args.args[0]
    assert 'scripts.postgres_test_reporting' in run.call_args.args[0]
    child = run.call_args.kwargs['env']
    assert 'PYTEST_PLUGINS' not in child
    assert 'PYTEST_DEBUG' not in child
    assert child['PYTEST_ADDOPTS'] == ''
    assert child['PYTEST_DISABLE_PLUGIN_AUTOLOAD'] == '1'


@pytest.mark.parametrize('exit_code', [0, 1, 2, 3, 4, 5])
def test_completed_pytest_exit_codes_are_propagated(setup, monkeypatch, exit_code):
    target, receipt, path = setup
    receipt['state'] = 'validated'
    path.write_text(json.dumps(receipt))
    monkeypatch.setattr(environment, 'verify_resources', lambda *args: receipt)
    monkeypatch.setattr(environment, 'run_tests', lambda *args: exit_code)
    assert environment.operate('test', path) == exit_code
    assert provenance.read_receipt(path)['state'] == 'tested'


def test_persistent_receipt_location_uses_effective_home_without_environment_override(monkeypatch, tmp_path):
    monkeypatch.setattr(provenance, 'ROOT', None)
    monkeypatch.setattr(provenance.pwd, 'getpwuid', lambda uid: type('User', (), {'pw_dir': str(tmp_path)})())
    monkeypatch.setenv('HOME', '/tmp/unapproved-home')
    assert provenance.receipt_path(RUN) == (tmp_path / '.local' / 'state' /
                                            'jobtracker-postgres-tests' /
                                            RUN / 'receipt.json')
    with pytest.raises(UnsafeTestTarget):
        provenance.receipt_path('invalid')


@pytest.mark.parametrize('defect', ['root_mode', 'run_symlink', 'lock_symlink', 'lock_mode', 'lock_hardlink'])
def test_persistent_receipt_rejects_unsafe_filesystem_objects(setup, defect):
    _, _, path = setup
    if defect == 'root_mode':
        path.parent.parent.chmod(0o777)
    elif defect == 'run_symlink':
        moved = path.parent.with_name('saved-run')
        path.parent.rename(moved)
        path.parent.symlink_to(moved)
    elif defect == 'lock_symlink':
        lock = path.parent / '.lock'
        lock.rename(path.parent / 'saved-lock')
        lock.symlink_to(path.parent / 'saved-lock')
    elif defect == 'lock_mode':
        (path.parent / '.lock').chmod(0o644)
    else:
        os.link(path.parent / '.lock', path.parent / 'other-lock')
    with pytest.raises((UnsafeTestTarget, OSError)):
        provenance.read_receipt(path)


def test_atomic_receipt_replacement_keeps_lock_and_previous_evidence(setup, monkeypatch):
    _, receipt, path = setup
    previous = path.read_bytes()
    with provenance.locked_receipt(path) as (handle, current):
        with pytest.raises(UnsafeTestTarget):
            with provenance.locked_receipt(path):
                pytest.fail('A second lease must not acquire a replaced receipt')
        current['state'] = 'provisioned'
        provenance.write_receipt(handle, current)
        with pytest.raises(UnsafeTestTarget):
            with provenance.locked_receipt(path):
                pytest.fail('The stable lock must survive receipt replacement')
        assert path.read_bytes() != previous
    assert provenance.read_receipt(path)['state'] == 'provisioned'


@pytest.mark.parametrize('failure', ['write', 'file_sync', 'directory_sync', 'interrupt'])
def test_atomic_receipt_failure_never_authorizes_followup_mutation(setup, monkeypatch, failure):
    _, receipt, path = setup
    before = path.read_bytes()
    original_sync = provenance.os.fsync
    original_dumps = provenance.json.dumps
    original_directory_sync = provenance._sync_directory
    mutations = MagicMock(side_effect=AssertionError('No Docker mutation allowed'))
    monkeypatch.setattr(provenance, 'docker_mutation', mutations)

    def fail_write(value):
        if failure == 'write':
            raise OSError('synthetic sensitive write error')
        if failure == 'interrupt':
            raise KeyboardInterrupt
        return original_dumps(value)

    def fail_sync(fd):
        if failure == 'file_sync':
            raise OSError('synthetic sensitive sync error')
        return original_sync(fd)

    def fail_directory(path_to_sync):
        if failure == 'directory_sync':
            raise OSError('synthetic sensitive directory error')
        return original_directory_sync(path_to_sync)

    with provenance.locked_receipt(path) as (handle, current):
        monkeypatch.setattr(provenance.json, 'dumps', fail_write)
        monkeypatch.setattr(provenance.os, 'fsync', fail_sync)
        monkeypatch.setattr(provenance, '_sync_directory', fail_directory)
        current['state'] = 'provisioned'
        with pytest.raises((OSError, KeyboardInterrupt)):
            provenance.write_receipt(handle, current)
        assert handle.poisoned
        with pytest.raises(UnsafeTestTarget):
            provenance.write_receipt(handle, current)
    if failure != 'directory_sync':
        assert path.read_bytes() == before
    mutations.assert_not_called()


def test_failed_operation_lease_write_precedes_resource_checks(setup, monkeypatch):
    _, _, path = setup
    checks = MagicMock(side_effect=AssertionError('No resource checks or mutations'))
    monkeypatch.setattr(environment, 'verify_resources', checks)
    monkeypatch.setattr(environment, 'docker_mutation', checks)
    monkeypatch.setattr(environment, 'write_receipt',
                        MagicMock(side_effect=OSError('synthetic persistence failure')))
    with pytest.raises(OSError):
        environment.operate('provision', path)
    checks.assert_not_called()


@pytest.mark.parametrize('value', ['missing', None, [], 'invalid', {'bad': {}},
                                   {'bad': None}, {'bad': 'invalid'}])
def test_network_membership_requires_explicit_valid_mapping(setup, value):
    _, receipt, _ = setup
    info = network_info(receipt, [])
    if value == 'missing':
        info.pop('Containers')
    else:
        info['Containers'] = value
    with pytest.raises(UnsafeTestTarget):
        provenance.validate_network(receipt, info, [])


@pytest.mark.parametrize('name', ['PGDATA', 'POSTGRES_USER', 'POSTGRES_DB', 'POSTGRES_PASSWORD'])
@pytest.mark.parametrize('duplicate', ['identical', 'conflicting'])
def test_duplicate_protected_container_environment_rejected(setup, name, duplicate):
    target, receipt, _ = setup
    info = container_info(target, receipt)
    original = next(value for value in info['Config']['Env'] if value.startswith(f'{name}='))
    info['Config']['Env'].append(original if duplicate == 'identical' else f'{name}=conflicting')
    with pytest.raises(UnsafeTestTarget):
        provenance.validate_container(target, receipt, info)


def test_recovery_keyboard_interrupt_preserves_lease_and_sanitized_error(setup, monkeypatch):
    target, receipt, path = setup
    receipt['state'] = 'failed'
    path.write_text(json.dumps(receipt))
    _, calls = recovery_transport(monkeypatch, target, receipt)
    monkeypatch.setattr(environment, 'docker_mutation',
                        MagicMock(side_effect=KeyboardInterrupt))
    with pytest.raises(environment.RecoveryInterrupted) as error:
        environment.recover_failed(path)
    assert SECRET not in str(error.value)
    retained = provenance.read_receipt(path)
    assert retained['state'] == 'recovering'
    assert retained['operation_nonce']
    assert retained['recovery_failure_code'] == 'RECOVERY_INTERRUPTED'
    with pytest.raises(UnsafeTestTarget):
        environment.recover_failed(path)


def test_network_only_recovery_rechecks_late_membership(setup, monkeypatch):
    target, receipt, path = setup
    receipt.update(state='failed', failure_code='NETWORK_CREATE')
    receipt.pop('container_id')
    receipt.pop('container_created')
    path.write_text(json.dumps(receipt))
    state, calls = recovery_transport(monkeypatch, target, receipt,
                                      fail_step='late_member')
    state['container'] = False
    state['running'] = False
    with pytest.raises(environment.RecoveryInterrupted):
        environment.recover_failed(path)
    assert not any(args[:2] == ['network', 'rm'] for args in calls)


@pytest.mark.parametrize('failure', ['replace', 'temporary_identity', 'destination_identity'])
def test_receipt_replacement_refuses_identity_changes(setup, monkeypatch, failure):
    _, receipt, path = setup
    previous = path.read_bytes()
    real_replace = provenance.os.replace
    real_regular = provenance._regular_file

    def replace(source, destination):
        if failure == 'replace':
            raise OSError('synthetic replace failure')
        return real_replace(source, destination)

    def regular(candidate):
        info = real_regular(candidate)
        if failure == 'temporary_identity' and candidate.name.startswith('.receipt-'):
            return type('Changed', (), {'st_dev': info.st_dev, 'st_ino': info.st_ino + 1})()
        return info

    with provenance.locked_receipt(path) as (handle, current):
        if failure == 'destination_identity':
            original_check = handle._check_destination
            checks = 0

            def changed_destination():
                nonlocal checks
                checks += 1
                if checks == 2:
                    provenance.refuse()
                return original_check()

            monkeypatch.setattr(handle, '_check_destination', changed_destination)
        monkeypatch.setattr(provenance.os, 'replace', replace)
        monkeypatch.setattr(provenance, '_regular_file', regular)
        with pytest.raises((UnsafeTestTarget, OSError)):
            provenance.write_receipt(handle, {**current, 'state': 'provisioned'})
        assert handle.poisoned
    assert path.read_bytes() == previous


@pytest.mark.parametrize('unsafe', ['symlink', 'fifo', 'mode', 'hardlink'])
def test_receipt_read_rejects_unsafe_object(setup, unsafe):
    _, _, path = setup
    saved = path.with_name('saved-receipt')
    if unsafe in {'symlink', 'fifo'}:
        path.rename(saved)
        if unsafe == 'symlink':
            path.symlink_to(saved)
        else:
            os.mkfifo(path, 0o600)
    elif unsafe == 'mode':
        path.chmod(0o644)
    else:
        os.link(path, saved)
    with pytest.raises(UnsafeTestTarget):
        provenance.read_receipt(path)


@pytest.mark.parametrize('event', ['before_terminal', 'during_terminal', 'after_terminal'])
def test_operation_terminal_interruption_never_rewrites_success(setup, monkeypatch, event):
    _, receipt, path = setup
    receipt['state'] = 'validated'
    path.write_text(json.dumps(receipt))
    monkeypatch.setattr(environment, 'verify_resources', lambda *args: receipt)
    monkeypatch.setattr(environment, 'run_tests', lambda *args: 5)
    original_write = environment.write_receipt
    writes = 0

    def interrupt(stream, value):
        nonlocal writes
        writes += 1
        if writes == 2 and event == 'during_terminal':
            raise KeyboardInterrupt
        original_write(stream, value)
        if writes == 2 and event == 'after_terminal':
            raise KeyboardInterrupt

    if event == 'before_terminal':
        monkeypatch.setattr(environment, 'run_tests', lambda *args: (_ for _ in ()).throw(KeyboardInterrupt()))
    monkeypatch.setattr(environment, 'write_receipt', interrupt)
    with pytest.raises(UnsafeTestTarget):
        environment.operate('test', path)
    retained = provenance.read_receipt(path)
    assert retained['state'] == ('tested' if event == 'after_terminal' else 'testing')
    if event == 'after_terminal':
        assert retained['operation_nonce'] is None
    else:
        assert retained['operation_nonce']
    assert writes == 2


@pytest.mark.parametrize('point', ['after_stop', 'before_terminal', 'after_terminal'])
def test_recovery_persistence_failure_blocks_followup_mutations(setup, monkeypatch, point):
    target, receipt, path = setup
    receipt.update(state='failed', failure_code='RUNTIME_BINDING')
    path.write_text(json.dumps(receipt))
    state, calls = recovery_transport(monkeypatch, target, receipt)
    original_write = environment.write_receipt
    writes = 0

    def interrupted_write(stream, value):
        nonlocal writes
        writes += 1
        if (point == 'after_stop' and writes == 2) or (point == 'before_terminal' and writes == 4):
            raise KeyboardInterrupt
        original_write(stream, value)
        if point == 'after_terminal' and writes == 4:
            raise KeyboardInterrupt

    monkeypatch.setattr(environment, 'write_receipt', interrupted_write)
    with pytest.raises(environment.RecoveryInterrupted):
        environment.recover_failed(path)
    saved = json.loads(path.read_text())
    mutations = [args for args in calls if args[0] in {'stop', 'rm'} or args[:2] == ['network', 'rm']]
    if point == 'after_stop':
        assert mutations == [['stop', '--timeout=10', CONTAINER]]
        assert saved['state'] == 'recovering'
    else:
        assert mutations == [['stop', '--timeout=10', CONTAINER], ['rm', CONTAINER],
                             ['network', 'rm', NETWORK]]
        assert saved['state'] == ('recovered' if point == 'after_terminal' else 'recovering')
    assert state['unexpected'] == []


def test_creation_preflight_failure_reports_fixed_stage(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(provenance, 'ROOT', tmp_path)
    monkeypatch.setenv('RUN_ISOLATED_POSTGRES_TESTS', '1')
    for key in ('PG_TEST_RECEIPT', 'PG_TEST_RUN_ID', 'PG_TEST_PASSWORD', 'PG_TEST_OPERATION_NONCE'):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(environment.secrets, 'token_hex', lambda count: RUN if count == 16 else SECRET)
    monkeypatch.setattr(environment, 'endpoint', lambda: ENDPOINT)
    mutation = MagicMock(side_effect=AssertionError('No mutation permitted'))
    monkeypatch.setattr(environment, 'docker_mutation', mutation)
    monkeypatch.setattr(environment, 'docker', MagicMock(side_effect=UnsafeTestTarget('synthetic sensitive detail')))
    with pytest.raises(UnsafeTestTarget):
        environment.create()
    output = capsys.readouterr()
    assert 'Creation failed [PREFLIGHT]' in output.err
    assert SECRET not in output.out + output.err
    mutation.assert_not_called()


@pytest.mark.parametrize('point', ['write', 'flush'])
def test_actual_temporary_write_and_flush_fail_closed(setup, monkeypatch, point):
    _, _, path = setup
    previous = path.read_bytes()
    real_fdopen = provenance.os.fdopen

    class FailingOutput:
        def __init__(self, stream):
            self.stream = stream

        def __enter__(self):
            self.stream.__enter__()
            return self

        def __exit__(self, *args):
            return self.stream.__exit__(*args)

        def write(self, data):
            if point == 'write':
                raise OSError('synthetic write failure')
            return self.stream.write(data)

        def flush(self):
            if point == 'flush':
                raise OSError('synthetic flush failure')
            return self.stream.flush()

    with provenance.locked_receipt(path) as (handle, current):
        monkeypatch.setattr(provenance.os, 'fdopen', lambda *args, **kwargs: FailingOutput(
            real_fdopen(*args, **kwargs)))
        with pytest.raises(OSError):
            provenance.write_receipt(handle, {**current, 'state': 'provisioned'})
        assert handle.poisoned
    assert path.read_bytes() == previous


def test_receipt_read_rejects_descriptor_path_identity_change(setup, monkeypatch):
    _, _, path = setup
    alternate = path.parent / 'alternate-regular-file'
    alternate.write_bytes(path.read_bytes())
    alternate.chmod(0o600)
    real_open = provenance.os.open

    def swapped_open(candidate, flags, *args, **kwargs):
        if candidate == path and flags & os.O_NONBLOCK:
            return real_open(alternate, flags, *args, **kwargs)
        return real_open(candidate, flags, *args, **kwargs)

    monkeypatch.setattr(provenance.os, 'open', swapped_open)
    with pytest.raises(UnsafeTestTarget):
        provenance.read_receipt(path)


@pytest.mark.parametrize('point', ['replace', 'directory_sync'])
def test_recovery_real_writer_failure_after_stop_prevents_removal(setup, monkeypatch, point):
    target, receipt, path = setup
    receipt.update(state='failed', failure_code='RUNTIME_BINDING')
    path.write_text(json.dumps(receipt))
    state, calls = recovery_transport(monkeypatch, target, receipt)
    real_replace = provenance.os.replace
    real_sync = provenance._sync_directory
    replacements = 0
    syncs = 0

    def replace(source, destination):
        nonlocal replacements
        replacements += 1
        if point == 'replace' and replacements == 2:
            raise OSError('synthetic sensitive replace error')
        return real_replace(source, destination)

    def sync(directory):
        nonlocal syncs
        syncs += 1
        if point == 'directory_sync' and syncs == 2:
            raise OSError('synthetic sensitive directory sync error')
        return real_sync(directory)

    monkeypatch.setattr(provenance.os, 'replace', replace)
    monkeypatch.setattr(provenance, '_sync_directory', sync)
    with pytest.raises(environment.RecoveryInterrupted) as error:
        environment.recover_failed(path)
    assert 'synthetic sensitive' not in str(error.value)
    assert [args for args in calls if args[0] in {'stop', 'rm'} or args[:2] == ['network', 'rm']] == [
        ['stop', '--timeout=10', CONTAINER]]
    assert json.loads(path.read_text())['state'] == 'recovering'
    assert state['unexpected'] == []


@pytest.mark.parametrize('interruption,expected_state,expected_code', [
    (KeyboardInterrupt, 'provisioning', 'OPERATION_INTERRUPTED'),
    (SystemExit, 'provisioning', 'OPERATION_INTERRUPTED'),
    (RuntimeError, 'failed', 'OPERATION_FAILED'),
])
def test_operation_interruption_keeps_lease_and_blocks_later_mutations(
        setup, monkeypatch, interruption, expected_state, expected_code):
    _, _, path = setup
    mutation = MagicMock(side_effect=interruption('synthetic sensitive failure'))
    monkeypatch.setattr(environment, 'verify_resources', lambda *args: None)
    monkeypatch.setattr(environment, 'docker_mutation', mutation)

    def provision(_target):
        mutation(['start', CONTAINER], {})
        mutation(['rm', CONTAINER], {})  # Must remain unreachable.

    monkeypatch.setattr(environment, 'provision', provision)
    with pytest.raises(UnsafeTestTarget, match='separate recovery review') as error:
        environment.operate('provision', path)
    assert 'synthetic sensitive' not in str(error.value)
    mutation.assert_called_once_with(['start', CONTAINER], {})
    retained = json.loads(path.read_text())
    assert retained['state'] == expected_state
    assert retained['operation_failure_code'] == expected_code
    assert bool(retained['operation_nonce']) == (expected_state == 'provisioning')
    with pytest.raises(UnsafeTestTarget):
        environment.operate('provision', path)
    mutation.assert_called_once()


def test_poisoned_operation_handle_never_receives_another_write(setup, monkeypatch):
    _, _, path = setup
    original_lock = environment.locked_receipt
    held = []

    @contextmanager
    def capture_lock(receipt_path):
        with original_lock(receipt_path) as pair:
            held.append(pair[0])
            yield pair

    def interrupted_provision(_target):
        held[0].poisoned = True  # Simulate an uncertain receipt persistence result.
        raise RuntimeError('synthetic persistence failure')

    monkeypatch.setattr(environment, 'locked_receipt', capture_lock)
    monkeypatch.setattr(environment, 'verify_resources', lambda *args: None)
    monkeypatch.setattr(environment, 'provision', interrupted_provision)
    write = MagicMock(wraps=environment.write_receipt)
    monkeypatch.setattr(environment, 'write_receipt', write)
    with pytest.raises(UnsafeTestTarget):
        environment.operate('provision', path)
    assert write.call_count == 1  # Active lease only; no poisoned-handle write.
    retained = json.loads(path.read_text())
    assert retained['state'] == 'provisioning' and retained['operation_nonce']
