# Copyright 2023 Canonical Ltd.
# See LICENSE file for licensing details.

from __future__ import annotations

import collections
import datetime
import re
from collections.abc import Callable
from typing import Literal, cast
from unittest.mock import ANY

import pytest
from scenario import Context, Relation, Secret, State, errors

import ops
from test.charms.test_secrets.src.charm import Result, SecretsCharm
from tests.helpers import trigger


class Charm(ops.CharmBase):
    def __init__(self, framework: ops.Framework):
        super().__init__(framework)
        for evt in self.on.events().values():
            framework.observe(evt, self._on_event)

    def _on_event(self, event: ops.EventBase):
        pass


def test_get_secret_no_secret():
    ctx = Context(Charm, meta={'name': 'local'})
    with ctx(ctx.on.update_status(), State()) as mgr:
        with pytest.raises(ops.SecretNotFoundError):
            assert mgr.charm.model.get_secret(id='foo')
        with pytest.raises(ops.SecretNotFoundError):
            assert mgr.charm.model.get_secret(label='foo')


@pytest.mark.parametrize('owner', ('app', 'unit'))
def test_get_secret(owner: Literal['app', 'unit']):
    ctx = Context(Charm, meta={'name': 'local'})
    secret = Secret({'a': 'b'}, owner=owner)
    with ctx(
        state=State(secrets={secret}),
        event=ctx.on.update_status(),
    ) as mgr:
        assert mgr.charm.model.get_secret(id=secret.id).get_content()['a'] == 'b'


@pytest.mark.parametrize('owner', ('app', 'unit'))
def test_get_secret_get_refresh(owner: Literal['app', 'unit']):
    ctx = Context(Charm, meta={'name': 'local'})
    secret = Secret(
        tracked_content={'a': 'b'},
        latest_content={'a': 'c'},
        owner=owner,
    )
    with ctx(
        ctx.on.update_status(),
        State(secrets={secret}),
    ) as mgr:
        charm = mgr.charm
        assert charm.model.get_secret(id=secret.id).get_content(refresh=True)['a'] == 'c'


@pytest.mark.parametrize('app', (True, False))
def test_get_secret_nonowner_peek_update(app: bool):
    ctx = Context(Charm, meta={'name': 'local'})
    secret = Secret(
        tracked_content={'a': 'b'},
        latest_content={'a': 'c'},
    )
    with ctx(
        ctx.on.update_status(),
        State(
            leader=app,
            secrets={secret},
        ),
    ) as mgr:
        charm = mgr.charm
        assert charm.model.get_secret(id=secret.id).get_content()['a'] == 'b'
        assert charm.model.get_secret(id=secret.id).peek_content()['a'] == 'c'
        # Verify that the peek has not refreshed:
        assert charm.model.get_secret(id=secret.id).get_content()['a'] == 'b'

        assert charm.model.get_secret(id=secret.id).get_content(refresh=True)['a'] == 'c'
        assert charm.model.get_secret(id=secret.id).get_content()['a'] == 'c'


@pytest.mark.parametrize('owner', ('app', 'unit'))
def test_get_secret_owner_peek_update(owner: Literal['app', 'unit']):
    ctx = Context(Charm, meta={'name': 'local'})
    secret = Secret(
        tracked_content={'a': 'b'},
        latest_content={'a': 'c'},
        owner=owner,
    )
    with ctx(
        ctx.on.update_status(),
        State(
            secrets={secret},
        ),
    ) as mgr:
        charm = mgr.charm
        assert charm.model.get_secret(id=secret.id).get_content()['a'] == 'b'
        assert charm.model.get_secret(id=secret.id).peek_content()['a'] == 'c'
        # Verify that the peek has not refreshed:
        assert charm.model.get_secret(id=secret.id).get_content()['a'] == 'b'
        assert charm.model.get_secret(id=secret.id).get_content(refresh=True)['a'] == 'c'


@pytest.mark.parametrize('owner', ('app', 'unit'))
def test_secret_changed_owner_evt_fails(owner: Literal['app', 'unit']):
    ctx = Context(Charm, meta={'name': 'local'})
    secret = Secret(
        tracked_content={'a': 'b'},
        latest_content={'a': 'c'},
        owner=owner,
    )
    with pytest.raises(ValueError):
        _ = ctx.on.secret_changed(secret)


@pytest.mark.parametrize(
    'evt_suffix,revision',
    [
        ('rotate', None),
        ('expired', 1),
        ('remove', 1),
    ],
)
def test_consumer_events_failures(evt_suffix: str, revision: int | None):
    ctx = Context(Charm, meta={'name': 'local'})
    secret = Secret(
        tracked_content={'a': 'b'},
        latest_content={'a': 'c'},
    )
    kwargs: dict[str, Secret | int] = {'secret': secret}
    if revision is not None:
        kwargs['revision'] = revision
    with pytest.raises(ValueError):
        _ = getattr(ctx.on, f'secret_{evt_suffix}')(**kwargs)


@pytest.mark.parametrize('app', (True, False))
def test_add(app: bool):
    ctx = Context(Charm, meta={'name': 'local'})
    with ctx(
        ctx.on.update_status(),
        State(leader=app),
    ) as mgr:
        charm = mgr.charm
        if app:
            charm.app.add_secret({'foo': 'bar'}, label='mylabel')
        else:
            charm.unit.add_secret({'foo': 'bar'}, label='mylabel')
        output = mgr.run()

    assert output.secrets
    secret = output.get_secret(label='mylabel')
    assert secret.latest_content == secret.tracked_content == {'foo': 'bar'}
    assert secret.label == 'mylabel'


def test_add_app_secret_not_leader():
    ctx = Context(Charm, meta={'name': 'local'})
    with ctx(ctx.on.update_status(), State(leader=False)) as mgr:
        # Juju's secret-add only lets the leader create a secret owned by the application.
        with pytest.raises(ops.ModelError, match='this unit is not the leader'):
            mgr.charm.app.add_secret({'foo': 'bar'}, label='mylabel')
        output = mgr.run()

    assert not output.secrets


@pytest.mark.parametrize('first_owner', ('app', 'unit'))
@pytest.mark.parametrize('second_owner', ('app', 'unit'))
def test_add_secret_label_used_in_same_hook(first_owner: str, second_owner: str):
    ctx = Context(Charm, meta={'name': 'local'})
    with ctx(ctx.on.update_status(), State(leader=True)) as mgr:
        charm = mgr.charm
        getattr(charm, first_owner).add_secret({'foo': 'bar'}, label='mylabel')
        # Juju rejects the label whatever the owners of the two secrets are.
        with pytest.raises(ops.ModelError, match='secret with label "mylabel" already exists'):
            getattr(charm, second_owner).add_secret({'foo': 'baz'}, label='mylabel')
        output = mgr.run()

    (secret,) = output.secrets
    assert secret.latest_content == {'foo': 'bar'}


@pytest.mark.parametrize(
    'owner,juju_version,message',
    [
        ('unit', '3.6.14', 'cannot apply changes: creating secrets: secret with label "mylabel"'),
        ('app', '3.6.14', 'cannot apply changes: creating secrets: secret with label "mylabel"'),
        ('unit', '4.0.0', 'cannot apply changes: create secrets: creating secret "'),
        ('app', '4.0.0', 'cannot apply changes: executing leadership func: create secrets: '),
    ],
)
def test_add_secret_label_used_in_earlier_hook(
    owner: Literal['unit', 'app'],
    juju_version: str,
    message: str,
    monkeypatch: pytest.MonkeyPatch,
):
    # The hook's changes are rejected when Juju commits them, so this is never wrapped.
    monkeypatch.setenv('SCENARIO_BARE_CHARM_ERRORS', 'false')
    existing = Secret({'foo': 'bar'}, label='mylabel', owner=owner)
    ctx = Context(Charm, meta={'name': 'local'}, juju_version=juju_version)
    with ctx(ctx.on.update_status(), State(leader=True, secrets={existing})) as mgr:
        # In Juju, secret-add succeeds: the label is only checked when the hook ends.
        getattr(mgr.charm, owner).add_secret({'foo': 'baz'}, label='mylabel')
        with pytest.raises(errors.HookCommitError, match=re.escape(message)):
            mgr.run()


@pytest.mark.parametrize(
    'existing_owner,new_owner,juju_version,message',
    [
        (
            'app',
            'unit',
            '3.6.14',
            'cannot apply changes: creating secrets: '
            'secret label "mylabel" for application "local" already exists',
        ),
        (
            'unit',
            'app',
            '3.6.14',
            'cannot apply changes: creating secrets: '
            'secret label "mylabel" for a unit of application "local" already exists',
        ),
        ('app', 'unit', '4.0.0', 'secret with label "mylabel" already exists'),
        ('unit', 'app', '4.0.0', 'secret with label "mylabel" already exists'),
    ],
)
def test_add_secret_label_used_in_earlier_hook_by_other_owner(
    existing_owner: Literal['unit', 'app'],
    new_owner: Literal['unit', 'app'],
    juju_version: str,
    message: str,
    monkeypatch: pytest.MonkeyPatch,
):
    # App and unit secrets share labels. A non-leader sees the app's secrets too,
    # so it can't give a unit secret one of their labels either.
    monkeypatch.setenv('SCENARIO_BARE_CHARM_ERRORS', 'false')
    existing = Secret({'foo': 'bar'}, label='mylabel', owner=existing_owner)
    ctx = Context(Charm, meta={'name': 'local'}, juju_version=juju_version)
    leader = new_owner == 'app'
    with ctx(ctx.on.update_status(), State(leader=leader, secrets={existing})) as mgr:
        getattr(mgr.charm, new_owner).add_secret({'foo': 'baz'}, label='mylabel')
        with pytest.raises(errors.HookCommitError) as exc_info:
            mgr.run()

    (actual,) = exc_info.value.messages
    assert actual.endswith(message)


def test_add_secret_label_used_in_earlier_hook_and_removed(monkeypatch: pytest.MonkeyPatch):
    # Juju creates a hook's secrets before it removes any, so removing the old
    # secret first doesn't free its label for a new one in the same hook.
    monkeypatch.setenv('SCENARIO_BARE_CHARM_ERRORS', 'false')
    existing = Secret({'foo': 'bar'}, label='mylabel', owner='unit')
    ctx = Context(Charm, meta={'name': 'local'})
    with ctx(ctx.on.update_status(), State(leader=True, secrets={existing})) as mgr:
        mgr.charm.model.get_secret(label='mylabel').remove_all_revisions()
        mgr.charm.unit.add_secret({'foo': 'baz'}, label='mylabel')
        with pytest.raises(errors.HookCommitError, match='secret with label "mylabel"'):
            mgr.run()


def test_add_secret_labels_used_in_earlier_hook_messages(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv('SCENARIO_BARE_CHARM_ERRORS', 'false')
    first = Secret({'foo': 'bar'}, label='first', owner='unit')
    second = Secret({'foo': 'bar'}, label='second', owner='unit')
    ctx = Context(Charm, meta={'name': 'local'}, juju_version='3.6.14')
    with ctx(ctx.on.update_status(), State(leader=True, secrets={first, second})) as mgr:
        mgr.charm.unit.add_secret({'foo': 'baz'}, label='first')
        mgr.charm.unit.add_secret({'foo': 'baz'}, label='second')
        with pytest.raises(errors.HookCommitError) as exc_info:
            mgr.run()

    assert exc_info.value.messages == [
        'cannot apply changes: creating secrets: secret with label "first" already exists',
        'cannot apply changes: creating secrets: secret with label "second" already exists',
    ]


def test_add_secret_label_used_by_observed_secret():
    # A label on a secret the charm only observes is a consumer label, which isn't checked.
    observed = Secret({'foo': 'bar'}, label='mylabel')
    ctx = Context(Charm, meta={'name': 'local'})
    with ctx(ctx.on.update_status(), State(leader=True, secrets={observed})) as mgr:
        mgr.charm.unit.add_secret({'foo': 'baz'}, label='mylabel')
        output = mgr.run()

    assert len(output.secrets) == 2


def test_add_secret_label_free_after_remove():
    ctx = Context(Charm, meta={'name': 'local'})
    with ctx(ctx.on.update_status(), State(leader=True)) as mgr:
        charm = mgr.charm
        charm.unit.add_secret({'foo': 'bar'}, label='mylabel').remove_all_revisions()
        charm.unit.add_secret({'foo': 'baz'}, label='mylabel')
        output = mgr.run()

    assert output.get_secret(label='mylabel').latest_content == {'foo': 'baz'}


def test_secrets_juju_2():
    # Juju 2.9 has no secret hook commands, so ops raises FileNotFoundError, as in production.
    secret = Secret({'a': 'b'}, owner='unit')
    ctx = Context(Charm, meta={'name': 'local'}, juju_version='2.9.44')
    with ctx(ctx.on.update_status(), State(secrets={secret})) as mgr:
        with pytest.raises(FileNotFoundError):
            mgr.charm.unit.add_secret({'foo': 'bar'})
        with pytest.raises(FileNotFoundError):
            mgr.charm.model.get_secret(id=secret.id).get_content()
        mgr.run()


@pytest.mark.parametrize('juju_version', ['3.0.0', '3.0.2'])
def test_secrets_juju_before_3_0_3(juju_version: str):
    # The secret hook commands changed in 3.0.2 and 3.0.3, and ops supports secrets from 3.0.3.
    ctx = Context(Charm, meta={'name': 'local'}, juju_version=juju_version)
    with ctx(ctx.on.update_status(), State()) as mgr:
        with pytest.raises(ops.ModelError, match=r'3\.0\.3'):
            mgr.charm.unit.add_secret({'foo': 'bar'})
        mgr.run()


_SECRET_COMMANDS: dict[str, Callable[[ops.model._ModelBackend, str], object]] = {
    'secret-add': lambda backend, id: backend.secret_add({'a': 'b'}),
    'secret-get': lambda backend, id: backend.secret_get(id=id),
    'secret-info-get': lambda backend, id: backend.secret_info_get(id=id),
    'secret-set': lambda backend, id: backend.secret_set(id, content={'a': 'c'}),
    'secret-grant': lambda backend, id: backend.secret_grant(id, 1),
    'secret-revoke': lambda backend, id: backend.secret_revoke(id, 1),
    'secret-remove': lambda backend, id: backend.secret_remove(id),
}


@pytest.mark.parametrize('command', _SECRET_COMMANDS)
@pytest.mark.parametrize(
    'juju_version,error', [('2.9.44', FileNotFoundError), ('3.0.2', ops.ModelError)]
)
def test_secret_commands_unsupported_juju_version(
    command: str, juju_version: str, error: type[Exception]
):
    secret = Secret({'a': 'b'}, owner='unit')
    ctx = Context(Charm, meta={'name': 'local'}, juju_version=juju_version)
    with ctx(ctx.on.update_status(), State(secrets={secret})) as mgr:
        with pytest.raises(error):
            _SECRET_COMMANDS[command](mgr.charm.model._backend, secret.id)
        mgr.run()


def test_secrets_juju_3_0_3():
    ctx = Context(Charm, meta={'name': 'local'}, juju_version='3.0.3')
    with ctx(ctx.on.update_status(), State()) as mgr:
        mgr.charm.unit.add_secret({'foo': 'bar'}, label='mylabel')
        output = mgr.run()

    assert output.get_secret(label='mylabel').latest_content == {'foo': 'bar'}


def test_set_legacy_behaviour():
    # in juju < 3.1.7, secret owners always used to track the latest revision.
    # ref: https://bugs.launchpad.net/juju/+bug/2037120
    ctx = Context(Charm, meta={'name': 'local'}, juju_version='3.1.6')
    rev1, rev2 = {'foo': 'bar'}, {'foo': 'baz', 'qux': 'roz'}
    with ctx(
        ctx.on.update_status(),
        State(),
    ) as mgr:
        charm = mgr.charm
        secret: ops.Secret = charm.unit.add_secret(rev1, label='mylabel')
        assert (
            secret.get_content()
            == secret.peek_content()
            == secret.get_content(refresh=True)
            == rev1
        )

        secret.set_content(rev2)
        # We need to get the secret again, because ops caches the content in
        # the object.
        secret = charm.model.get_secret(label='mylabel')
        assert (
            secret.get_content()
            == secret.peek_content()
            == secret.get_content(refresh=True)
            == rev2
        )

        state_out = mgr.run()

    assert (
        state_out.get_secret(label='mylabel').tracked_content
        == state_out.get_secret(label='mylabel').latest_content
        == rev2
    )


def test_set():
    ctx = Context(Charm, meta={'name': 'local'})
    rev1, rev2 = {'foo': 'bar'}, {'foo': 'baz', 'qux': 'roz'}
    with ctx(
        ctx.on.update_status(),
        State(),
    ) as mgr:
        charm = mgr.charm
        secret: ops.Secret = charm.unit.add_secret(rev1, label='mylabel')
        assert (
            secret.get_content()
            == secret.peek_content()
            == secret.get_content(refresh=True)
            == rev1
        )

        # TODO: if this is done in the same event hook, it's more complicated
        # than this. Figure out what we should do here.
        # Also the next test, for Juju 3.3
        secret.set_content(rev2)
        assert secret.get_content() == rev1
        assert secret.peek_content() == secret.get_content(refresh=True) == rev2

        state_out = mgr.run()

    assert (
        state_out.get_secret(label='mylabel').tracked_content
        == state_out.get_secret(label='mylabel').latest_content
        == rev2
    )


def test_set_juju33():
    ctx = Context(Charm, meta={'name': 'local'}, juju_version='3.3.1')
    rev1, rev2 = {'foo': 'bar'}, {'foo': 'baz', 'qux': 'roz'}
    with ctx(
        ctx.on.update_status(),
        State(),
    ) as mgr:
        charm = mgr.charm
        secret: ops.Secret = charm.unit.add_secret(rev1, label='mylabel')
        assert secret.get_content() == rev1

        secret.set_content(rev2)
        assert secret.get_content() == rev1
        assert secret.peek_content() == rev2
        assert secret.get_content(refresh=True) == rev2

        state_out = mgr.run()

    assert (
        state_out.get_secret(label='mylabel').tracked_content
        == state_out.get_secret(label='mylabel').latest_content
        == rev2
    )


@pytest.mark.parametrize('app', (True, False))
def test_meta(app: bool):
    ctx = Context(Charm, meta={'name': 'local'})
    secret = Secret(
        {'a': 'b'},
        owner='app' if app else 'unit',
        label='mylabel',
        description='foobarbaz',
        rotate=ops.SecretRotate.HOURLY,
    )
    with ctx(
        ctx.on.update_status(),
        State(
            leader=True,
            secrets={secret},
        ),
    ) as mgr:
        charm = mgr.charm
        assert charm.model.get_secret(label='mylabel')

        secret_obj = charm.model.get_secret(id=secret.id)
        info = secret_obj.get_info()

        assert secret_obj.label is None
        assert info.description == 'foobarbaz'
        assert info.label == 'mylabel'
        assert info.rotation == ops.SecretRotate.HOURLY


@pytest.mark.parametrize('leader', (True, False))
@pytest.mark.parametrize('owner', ('app', 'unit', None))
def test_secret_permission_model(leader: bool, owner: Literal['app', 'unit'] | None):
    expect_manage = bool(
        # if you're the leader and own this app secret
        (owner == 'app' and leader)
        # you own this secret
        or (owner == 'unit')
    )

    ctx = Context(Charm, meta={'name': 'local'})
    secret = Secret(
        {'a': 'b'},
        label='mylabel',
        owner=owner,
        description='foobarbaz',
        rotate=ops.SecretRotate.HOURLY,
    )
    secret_id = secret.id
    with ctx(
        ctx.on.update_status(),
        State(
            leader=leader,
            secrets={secret},
        ),
    ) as mgr:
        # can always view
        secret_obj: ops.Secret = mgr.charm.model.get_secret(id=secret_id)
        assert secret_obj.get_content()['a'] == 'b'
        assert secret_obj.peek_content()
        assert secret_obj.get_content(refresh=True)

        if expect_manage:
            assert secret_obj.get_content()
            assert secret_obj.peek_content()
            assert secret_obj.get_content(refresh=True)

            assert secret_obj.get_info()
            secret_obj.set_content({'foo': 'boo'})
            assert secret_obj.get_content() == {'a': 'b'}  # rev1!
            assert secret_obj.get_content(refresh=True) == {'foo': 'boo'}

            secret_obj.remove_all_revisions()

        else:  # cannot manage
            # nothing else to do directly if you can't get a hold of the Secret instance
            # but we can try some raw backend calls
            if owner is None:
                # The secret has been granted to this charm but it is not the
                # owner, so management operations should explain that.
                expected_message = f'You must own secret {secret_id!r}'
            else:
                # app-owned secret + non-leader: ops surfaces Juju's
                # "permission denied" message.
                expected_message = 'permission denied'
            with pytest.raises(ops.ModelError, match=expected_message):
                secret_obj.get_info()

            with pytest.raises(ops.ModelError, match=expected_message):
                secret_obj.set_content(content={'boo': 'foo'})


@pytest.mark.parametrize('app', (True, False))
def test_grant(app: bool):
    ctx = Context(Charm, meta={'name': 'local', 'requires': {'foo': {'interface': 'bar'}}})
    secret = Secret(
        {'a': 'b'},
        owner='unit',
        label='mylabel',
        description='foobarbaz',
        rotate=ops.SecretRotate.HOURLY,
    )
    with ctx(
        ctx.on.update_status(),
        State(
            relations=[Relation('foo', 'remote')],
            secrets={secret},
        ),
    ) as mgr:
        charm = mgr.charm
        secret_obj = charm.model.get_secret(label='mylabel')
        foo = charm.model.get_relation('foo')
        assert foo is not None
        if app:
            secret_obj.grant(relation=foo)
        else:
            secret_obj.grant(relation=foo, unit=foo.units.pop())
        output = mgr.run()
    vals = list(output.get_secret(label='mylabel').remote_grants.values())
    assert vals == [{'remote'}] if app else [{'remote/0'}]


def test_update_metadata():
    exp = datetime.datetime(2050, 12, 12)

    ctx = Context(Charm, meta={'name': 'local'})
    secret = Secret(
        {'a': 'b'},
        owner='unit',
        label='mylabel',
    )
    with ctx(
        ctx.on.update_status(),
        State(
            secrets={secret},
        ),
    ) as mgr:
        secret_obj = mgr.charm.model.get_secret(label='mylabel')
        secret_obj.set_info(
            label='babbuccia',
            description='blu',
            expire=exp,
            rotate=ops.SecretRotate.DAILY,
        )
        output = mgr.run()

    secret_out = output.get_secret(label='babbuccia')
    assert secret_out.label == 'babbuccia'
    assert secret_out.rotate == ops.SecretRotate.DAILY
    assert secret_out.description == 'blu'
    assert secret_out.expire == exp


@pytest.mark.parametrize('read', ('peek', 'refresh'))
def test_set_info_label_kept_after_read_in_same_hook(read: str):
    secret = Secret({'a': 'b'}, owner='unit', label='old-label')
    ctx = Context(Charm, meta={'name': 'local'})
    with ctx(ctx.on.update_status(), State(secrets={secret})) as mgr:
        secret_obj = mgr.charm.model.get_secret(id=secret.id, label='old-label')
        secret_obj.set_info(label='new-label')
        if read == 'peek':
            secret_obj.peek_content()
        else:
            secret_obj.get_content(refresh=True)
        output = mgr.run()

    assert output.get_secret(id=secret.id).label == 'new-label'


@pytest.mark.parametrize('read', ('peek', 'refresh'))
def test_event_secret_set_info_label_kept_after_read(read: str):
    class SecretCharm(ops.CharmBase):
        def __init__(self, framework: ops.Framework):
            super().__init__(framework)
            framework.observe(self.on.secret_rotate, self._on_secret_rotate)

        def _on_secret_rotate(self, event: ops.SecretRotateEvent):
            event.secret.set_info(label='new-label')
            assert event.secret.label == 'new-label'
            if read == 'peek':
                event.secret.peek_content()
            else:
                event.secret.get_content(refresh=True)

    secret = Secret({'a': 'b'}, owner='app', label='old-label')
    ctx = Context(SecretCharm, meta={'name': 'local'})
    output = ctx.run(ctx.on.secret_rotate(secret), State(leader=True, secrets={secret}))

    assert output.get_secret(id=secret.id).label == 'new-label'


@pytest.mark.parametrize('leader', (True, False))
def test_grant_after_add(leader: bool):
    class GrantingCharm(ops.CharmBase):
        def __init__(self, framework: ops.Framework):
            super().__init__(framework)
            framework.observe(self.on.start, self._on_start)

        def _on_start(self, _: ops.EventBase):
            if leader:
                secret = self.app.add_secret({'foo': 'bar'})
            else:
                secret = self.unit.add_secret({'foo': 'bar'})
            secret.grant(self.model.relations['bar'][0])

    state = State(leader=leader, relations={Relation('bar')})
    ctx = Context(GrantingCharm, meta={'name': 'foo', 'provides': {'bar': {'interface': 'bar'}}})
    ctx.run(ctx.on.start(), state)


def test_grant_nonowner():
    secret = Secret(
        {'a': 'b'},
        label='mylabel',
        description='foobarbaz',
        rotate=ops.SecretRotate.HOURLY,
    )
    secret_id = secret.id

    def post_event(charm: ops.CharmBase):
        secret_obj = charm.model.get_secret(id=secret_id)
        secret_obj = charm.model.get_secret(label='mylabel')
        foo = charm.model.get_relation('foo')
        assert foo is not None

        with pytest.raises(ops.ModelError):
            secret_obj.grant(relation=foo)

    trigger(
        State(
            relations={Relation('foo', 'remote')},
            secrets={secret},
        ),
        'update_status',
        Charm,
        meta={'name': 'local', 'requires': {'foo': {'interface': 'bar'}}},
        post_event=post_event,
    )


def test_add_grant_revoke_remove():
    class GrantingCharm(ops.CharmBase):
        pass

    ctx = Context(GrantingCharm, meta={'name': 'foo', 'provides': {'bar': {'interface': 'bar'}}})
    relation_remote_app = 'remote_secret_desirerer'
    relation_id = 42

    state = State(
        leader=True,
        relations={Relation('bar', remote_app_name=relation_remote_app, id=relation_id)},
    )

    with ctx(ctx.on.start(), state) as mgr:
        charm = mgr.charm
        secret = charm.app.add_secret({'foo': 'bar'}, label='mylabel')
        bar_relation = charm.model.relations['bar'][0]

        secret.grant(bar_relation)
        output = mgr.run()

    assert output.secrets
    scenario_secret = output.get_secret(label='mylabel')
    assert relation_remote_app in scenario_secret.remote_grants[relation_id]

    with ctx(ctx.on.start(), output) as mgr:
        charm = mgr.charm
        secret = charm.model.get_secret(label='mylabel')
        secret.revoke(bar_relation)
        output = mgr.run()

    scenario_secret = output.get_secret(label='mylabel')
    assert scenario_secret.remote_grants == {}

    with ctx(ctx.on.start(), output) as mgr:
        charm = mgr.charm
        secret = charm.model.get_secret(label='mylabel')
        secret.remove_all_revisions()
        output = mgr.run()

    with pytest.raises(KeyError):
        output.get_secret(label='mylabel')


def test_revoke_preexisting_remote_grant():
    class RevokeCharm(ops.CharmBase):
        def __init__(self, framework: ops.Framework):
            super().__init__(framework)
            framework.observe(self.on['db'].relation_broken, self._on_broken)

        def _on_broken(self, event: ops.RelationBrokenEvent):
            secret = self.model.get_secret(label='my-secret')
            secret.revoke(event.relation)

    ctx = Context(
        RevokeCharm,
        meta={'name': 'revoke-charm', 'provides': {'db': {'interface': 'x'}}},
    )
    relation = Relation('db', remote_app_name='remote-app', id=1)
    secret = Secret(
        {'token': 's3cret'},
        owner='app',
        label='my-secret',
        remote_grants={1: {'remote-app'}},
    )
    state = ctx.run(
        ctx.on.relation_broken(relation),
        State(leader=True, relations={relation}, secrets={secret}),
    )
    assert state.get_secret(label='my-secret').remote_grants == {}


def test_secret_removed_event():
    class SecretCharm(ops.CharmBase):
        def __init__(self, framework: ops.Framework):
            super().__init__(framework)
            framework.observe(self.on.secret_remove, self._on_secret_remove)

        def _on_secret_remove(self, event: ops.SecretRemoveEvent):
            event.secret.remove_revision(event.revision)

    ctx = Context(SecretCharm, meta={'name': 'foo'})
    secret = Secret({'a': 'b'}, owner='app')
    old_revision = 42
    state = ctx.run(
        ctx.on.secret_remove(secret, revision=old_revision),
        State(leader=True, secrets={secret}),
    )
    assert secret in state.secrets
    assert ctx.removed_secret_revisions == [old_revision]


def test_secret_expired_event():
    class SecretCharm(ops.CharmBase):
        def __init__(self, framework: ops.Framework):
            super().__init__(framework)
            framework.observe(self.on.secret_expired, self._on_secret_expired)

        def _on_secret_expired(self, event: ops.SecretExpiredEvent):
            event.secret.set_content({'password': 'newpass'})
            event.secret.remove_revision(event.revision)

    ctx = Context(SecretCharm, meta={'name': 'foo'})
    secret = Secret({'password': 'oldpass'}, owner='app')
    old_revision = 42
    state = ctx.run(
        ctx.on.secret_expired(secret, revision=old_revision),
        State(leader=True, secrets={secret}),
    )
    assert state.get_secret(id=secret.id).latest_content == {'password': 'newpass'}
    assert ctx.removed_secret_revisions == [old_revision]


def test_remove_bad_revision():
    class SecretCharm(ops.CharmBase):
        def __init__(self, framework: ops.Framework):
            super().__init__(framework)
            framework.observe(self.on.secret_remove, self._on_secret_remove)

        def _on_secret_remove(self, event: ops.SecretRemoveEvent):
            with pytest.raises(ValueError):
                event.secret.remove_revision(event.revision)

    ctx = Context(SecretCharm, meta={'name': 'foo'})
    secret = Secret({'a': 'b'}, owner='app')
    ctx.run(
        ctx.on.secret_remove(secret, revision=secret._latest_revision),
        State(leader=True, secrets={secret}),
    )
    ctx.run(
        ctx.on.secret_remove(secret, revision=secret._tracked_revision),
        State(leader=True, secrets={secret}),
    )


def test_secret_with_newer_latest_content_has_two_revisions():
    secret = Secret({'foo': '1'}, latest_content={'foo': '2'}, owner='unit', label='mylabel')
    same = Secret({'foo': '1'}, latest_content={'foo': '1'}, owner='unit', label='same')
    ctx = Context(Charm, meta={'name': 'local'})
    with ctx(ctx.on.update_status(), State(secrets={secret, same})) as mgr:
        assert mgr.charm.model.get_secret(label='mylabel').get_info().revision == 2
        assert mgr.charm.model.get_secret(label='same').get_info().revision == 1


def test_set_info_does_not_create_a_revision():
    secret = Secret({'foo': 'b'}, owner='unit', label='mylabel')
    ctx = Context(Charm, meta={'name': 'local'})
    with ctx(ctx.on.update_status(), State(secrets={secret})) as mgr:
        secret_obj = mgr.charm.model.get_secret(label='mylabel')
        secret_obj.set_info(description='only metadata')
        assert secret_obj.get_info().revision == 1
        secret_obj.set_content({'foo': 'c'})
        assert secret_obj.get_info().revision == 2
        state_out = mgr.run()
    assert state_out.get_secret(label='mylabel')._latest_revision == 2


@pytest.mark.parametrize('juju_version,expected', [('3.5.0', 3), ('3.6.0', 2)])
def test_set_same_content_revision(juju_version: str, expected: int):
    # Juju 3.6 does not create a new revision for identical content.
    secret = Secret({'foo': 'b'}, owner='unit', label='mylabel')
    ctx = Context(Charm, meta={'name': 'local'}, juju_version=juju_version)
    with ctx(ctx.on.update_status(), State(secrets={secret})) as mgr:
        secret_obj = mgr.charm.model.get_secret(label='mylabel')
        secret_obj.set_content({'foo': 'c'})
        secret_obj.set_content({'foo': 'c'})
        assert secret_obj.get_info().revision == expected


def test_revoke_without_grant():
    ctx = Context(Charm, meta={'name': 'local', 'requires': {'foo': {'interface': 'bar'}}})
    secret = Secret({'a': 'b'}, owner='unit', label='mylabel')
    with ctx(
        ctx.on.update_status(), State(relations=[Relation('foo', 'remote')], secrets={secret})
    ) as mgr:
        foo = mgr.charm.model.get_relation('foo')
        assert foo is not None
        # Revoking something that was never granted is accepted, as in Juju.
        mgr.charm.model.get_secret(label='mylabel').revoke(relation=foo)
        output = mgr.run()
    assert output.get_secret(label='mylabel').remote_grants == {}


@pytest.mark.parametrize('method', ['grant', 'revoke'])
@pytest.mark.parametrize(
    'leader,owner,unit,removed',
    [
        (True, 'app', None, False),
        (True, 'app', 'remote/0', False),
        (False, 'app', None, False),
        (False, None, None, False),
        (True, 'app', None, True),
    ],
)
def test_grant_revoke_gone_relation(
    method: str,
    leader: bool,
    owner: Literal['app'] | None,
    unit: str | None,
    removed: bool,
):
    # Juju checks the relation before it looks at the secret, so a relation
    # that's gone is the error, whatever the secret and the unit.
    ctx = Context(Charm, meta={'name': 'local', 'provides': {'foo': {'interface': 'bar'}}})
    secret = Secret({'a': 'b'}, owner=owner)
    with ctx(ctx.on.update_status(), State(leader=leader, secrets={secret})) as mgr:
        secret_obj = mgr.charm.model.get_secret(id=secret.id)
        if removed:
            secret_obj.remove_all_revisions()
        relation = mgr.charm.model.get_relation('foo', 7)
        assert relation is not None
        unit_obj = mgr.charm.model.get_unit(unit) if unit else None
        with pytest.raises(ops.RelationNotFoundError):
            getattr(secret_obj, method)(relation, unit=unit_obj)
        mgr.run()


@pytest.mark.parametrize(
    'method,error',
    [
        # Juju's secret-grant only finds the secrets that the unit can manage.
        ('grant', ops.SecretNotFoundError),
        # Juju's secret-revoke accepts the call and fails the hook when it
        # commits the change. ops.testing raises from revoke() instead.
        ('revoke', ops.ModelError),
    ],
)
def test_grant_revoke_follower_app_secret(method: str, error: type[ops.ModelError]):
    ctx = Context(Charm, meta={'name': 'local', 'provides': {'foo': {'interface': 'bar'}}})
    relation = Relation('foo', remote_app_name='remote')
    secret = Secret({'a': 'b'}, owner='app')
    state = State(leader=False, relations={relation}, secrets={secret})
    with ctx(ctx.on.update_status(), state) as mgr:
        foo = mgr.charm.model.get_relation('foo')
        assert foo is not None
        secret_obj = mgr.charm.model.get_secret(id=secret.id)
        with pytest.raises(ops.ModelError) as excinfo:
            getattr(secret_obj, method)(foo)
        assert type(excinfo.value) is error
        mgr.run()


@pytest.mark.parametrize('leader', [True, False])
def test_grant_unit_not_in_relation(leader: bool):
    ctx = Context(Charm, meta={'name': 'local', 'provides': {'foo': {'interface': 'bar'}}})
    relation = Relation('foo', remote_app_name='remote')
    secret = Secret({'a': 'b'}, owner='app')
    state = State(leader=leader, relations={relation}, secrets={secret})
    with ctx(ctx.on.update_status(), state) as mgr:
        foo = mgr.charm.model.get_relation('foo')
        assert foo is not None
        secret_obj = mgr.charm.model.get_secret(id=secret.id)
        with pytest.raises(ops.ModelError) as excinfo:
            secret_obj.grant(foo, unit=mgr.charm.model.get_unit('other/0'))
        assert type(excinfo.value) is ops.ModelError
        assert 'cannot specify unit "other/0" in relation to application "remote"' in str(
            excinfo.value
        )
        mgr.run()


def test_set_label_on_get():
    class SecretCharm(ops.CharmBase):
        def __init__(self, framework: ops.Framework):
            super().__init__(framework)
            framework.observe(self.on.start, self._on_start)

        def _on_start(self, _: ops.EventBase):
            id = self.unit.add_secret({'foo': 'bar'}).id
            secret = self.model.get_secret(id=id, label='label1')
            assert secret.label == 'label1'
            secret = self.model.get_secret(id=id, label='label2')
            assert secret.label == 'label2'

    ctx = Context(SecretCharm, meta={'name': 'foo'})
    state = ctx.run(ctx.on.start(), State())
    assert state.get_secret(label='label2').tracked_content == {'foo': 'bar'}


def test_no_additional_positional_arguments():
    with pytest.raises(TypeError):
        Secret({}, {})  # type: ignore


def test_default_values():
    contents = {'foo': 'bar'}
    secret = Secret(contents)
    assert secret.latest_content == secret.tracked_content == contents
    assert secret.id.startswith('secret:')
    assert secret.label is None
    assert secret.description is None
    assert secret.owner is None
    assert secret.rotate is None
    assert secret.expire is None
    assert secret.remote_grants == {}


def test_add_secret(secrets_context: Context[SecretsCharm]):
    state = State(leader=True)
    state = secrets_context.run(secrets_context.on.action('add-secret'), state)

    result = cast('Result', secrets_context.action_results)
    assert result is not None
    assert result.get('secretid')

    scenario_secret = next(iter(state.secrets))

    common_assertions(scenario_secret, result)

    assert result == {
        'after': {
            'info': ANY,  # relying on scaffolding check
            'tracked': {'foo': 'bar'},
            'latest': {'foo': 'bar'},
        },
        'secretid': ANY,
    }

    assert scenario_secret._tracked_revision == scenario_secret._latest_revision


@pytest.mark.parametrize(
    'fields',
    [
        '',
        'label',
        'description',
        'expire',
        'rotate',
        'label,description',
        'description,expire,rotate',
        'label,description,expire,rotate',
    ],
)
def test_add_secret_with_metadata(secrets_context: Context[SecretsCharm], fields: str):
    state = State(leader=True)
    state = secrets_context.run(
        secrets_context.on.action('add-with-meta', params={'fields': fields}), state
    )
    scenario_secret = next(iter(state.secrets))
    result = cast('Result', secrets_context.action_results)
    assert 'after' in result
    assert result['after']
    info = result['after']['info']
    assert info

    common_assertions(scenario_secret, result)

    if 'label' in fields:
        assert scenario_secret.label == 'label1'
        assert info['label'] == 'label1'
    if 'description' in fields:
        assert scenario_secret.description == 'description1'
        assert info['description'] == 'description1'
    if 'expire' in fields:
        assert scenario_secret.expire == datetime.datetime(2020, 1, 1, 0, 0, 0)
        assert info['expires'] == datetime.datetime(2020, 1, 1, 0, 0, 0)
    if 'rotate' in fields:
        assert scenario_secret.rotate == ops.SecretRotate.DAILY
        assert info['rotation'] == ops.SecretRotate.DAILY
        # https://github.com/canonical/operator/issues/2104
        assert info['rotates'] is None

    assert scenario_secret._tracked_revision == scenario_secret._latest_revision


@pytest.mark.parametrize('lookup_by', ['id', 'label'])
@pytest.mark.parametrize(
    'flow',
    [
        'content,label,description,expire,rotate',
        'content,description,content,description',
        'rotate,content,rotate,content,rotate',
        'label,content,label,content',
    ],
)
def test_set_secret(
    secrets_context: Context[SecretsCharm], flow: str, lookup_by: Literal['id', 'label']
):
    secret = Secret({'some': 'content'}, owner='app', id='theid', label='thelabel')
    state = State(leader=True, secrets={secret})
    params = {'flow': flow, f'secret{lookup_by}': f'the{lookup_by}'}
    state = secrets_context.run(secrets_context.on.action('set-secret-flow', params=params), state)
    scenario_secret = state.get_secret(id='theid')
    result = cast('Result', secrets_context.action_results)
    assert 'after' in result
    assert result['after']
    info = result['after']['info']
    assert info

    common_assertions(scenario_secret, result)

    counts = collections.Counter(flow.split(','))
    if counts['content']:
        assert result['after']['latest'] == {'val': str(counts['content'])}
    if counts['label']:
        assert info['label'] == f'label{counts["label"]}'
    if counts['description']:
        assert info['description'] == f'description{counts["description"]}'
    if counts['expire']:
        assert info['expires'] == datetime.datetime(2010 + counts['expire'], 1, 1, 0, 0)
    if counts['rotate']:
        rotation_values = ['sentinel', *ops.SecretRotate.__members__.values()]
        assert info['rotation'] == rotation_values[counts['rotate']]


def common_assertions(scenario_secret: Secret | None, result: Result):
    if scenario_secret:
        assert scenario_secret.owner == 'app'
        assert not scenario_secret.remote_grants

        after = result.get('after')
        assert after is not None
        info = after['info']
        assert info is not None
        # Verify that the unit and the scaffolding see the same data
        #
        # Scenario presents a secret with a full secret URI to the charm
        # however, the id on the scenario Secret object is a plain id
        assert scenario_secret.id.split('/')[-1] == info['id'].split('/')[-1]
        assert scenario_secret.label == info['label']
        assert scenario_secret._latest_revision == info['revision']
        assert scenario_secret.expire == info['expires']
        assert scenario_secret.rotate == info['rotation']
        assert scenario_secret.description == info['description']
        # https://github.com/canonical/operator/issues/2104
        assert info['rotates'] is None

        assert scenario_secret.tracked_content == after['tracked']
        assert scenario_secret.latest_content == after['latest']


@pytest.mark.parametrize('owner', ('app', 'unit'))
def test_secret_get_content_returns_copy(owner: Literal['app', 'unit']):
    """Mutating the dict returned by get_content() must not affect subsequent calls."""
    ctx = Context(Charm, meta={'name': 'local'})
    secret = Secret(
        tracked_content={'a': 'b'},
        latest_content={'a': 'c'},
        owner=owner,
    )
    with ctx(ctx.on.update_status(), State(secrets={secret})) as mgr:
        charm = mgr.charm
        secret_obj = charm.model.get_secret(id=secret.id)

    # Mutate tracked content returned by get_content().
    content = secret_obj.get_content()
    assert content == {'a': 'b'}
    content['a'] = 'MUTATED'
    content['extra'] = 'INJECTED'

    # A subsequent call must return the original data, unaffected.
    assert secret_obj.get_content() == {'a': 'b'}

    # Same check for refresh (latest_content path).
    refreshed = secret_obj.get_content(refresh=True)
    assert refreshed == {'a': 'c'}
    refreshed['a'] = 'MUTATED'

    assert secret_obj.get_content() == {'a': 'c'}
