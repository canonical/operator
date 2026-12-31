# Copyright 2019 Canonical Ltd.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
# http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

from __future__ import annotations

import os
import unittest.mock  # in this file, importing just 'patch' would be confusing

import pytest

import ops


@pytest.mark.parametrize(
    'vs,major,minor,tag,patch,build',
    [
        ('0.0.0', 0, 0, '', 0, 0),
        ('0.0.2', 0, 0, '', 2, 0),
        ('0.1.0', 0, 1, '', 0, 0),
        ('0.2.3', 0, 2, '', 3, 0),
        ('10.234.3456', 10, 234, '', 3456, 0),
        ('10.234.3456.1', 10, 234, '', 3456, 1),
        ('1.21-alpha12', 1, 21, 'alpha', 12, 0),
        ('1.21-alpha1.34', 1, 21, 'alpha', 1, 34),
        ('2.7', 2, 7, '', 0, 0),
    ],
)
def test_parsing(vs: str, major: int, minor: int, tag: str, patch: int, build: int):
    v = ops.JujuVersion(vs)
    assert v.major == major
    assert v.minor == minor
    assert v.tag == tag
    assert v.patch == patch
    assert v.build == build


@unittest.mock.patch.dict(os.environ, clear=True)
def test_from_environ():
    # JUJU_VERSION is not set
    with pytest.deprecated_call():
        v = ops.JujuVersion.from_environ()
    assert v == ops.JujuVersion('0.0.0')

    os.environ['JUJU_VERSION'] = 'no'
    with pytest.raises(RuntimeError, match='not a valid Juju version'):
        with pytest.deprecated_call():
            ops.JujuVersion.from_environ()

    os.environ['JUJU_VERSION'] = '2.8.0'
    with pytest.deprecated_call():
        v = ops.JujuVersion.from_environ()
    assert v == ops.JujuVersion('2.8.0')


def test_has_app_data():
    assert ops.JujuVersion('2.8.0').has_app_data()
    assert ops.JujuVersion('2.7.0').has_app_data()
    assert not ops.JujuVersion('2.6.9').has_app_data()


def test_is_dispatch_aware():
    assert ops.JujuVersion('2.8.0').is_dispatch_aware()
    assert not ops.JujuVersion('2.7.9').is_dispatch_aware()


def test_has_controller_storage():
    assert ops.JujuVersion('2.8.0').has_controller_storage()
    assert not ops.JujuVersion('2.7.9').has_controller_storage()


def test_has_secrets():
    assert ops.JujuVersion('3.0.3').has_secrets
    assert ops.JujuVersion('3.1.0').has_secrets
    assert not ops.JujuVersion('3.0.2').has_secrets
    assert not ops.JujuVersion('2.9.30').has_secrets


def test_pre_release_is_before_the_release():
    # 3.0-beta3 is earlier than 3.0.3, so does not have the 3.0.3 features.
    assert not ops.JujuVersion('3.0-beta3').has_secrets
    assert not ops.JujuVersion('3.0-beta3').supports_open_port_on_k8s
    assert ops.JujuVersion('3.1-beta1').has_secrets
    assert not ops.JujuVersion('2.8-rc1').has_controller_storage()
    assert ops.JujuVersion('2.8-rc1').has_app_data()
    assert not ops.JujuVersion('2.7-beta1').has_app_data()
    assert not ops.JujuVersion('2.8-beta1').is_dispatch_aware()
    assert not ops.JujuVersion('3.4-beta1').supports_pebble_log_forwarding
    assert not ops.JujuVersion('3.6-beta4').supports_pebble_identities
    assert not ops.JujuVersion('3.6-beta4').supports_pebble_metrics


def test_equality_with_other_types():
    assert ops.JujuVersion('3.6.0') != 3.6
    assert ops.JujuVersion('3.6.0') != None  # ruff: ignore[none-comparison]
    assert ops.JujuVersion('3.6.0') != (3, 6, 0)


def test_not_hashable():
    # JujuVersion compares equal to strings, so no hash can be consistent with equality.
    with pytest.raises(TypeError):
        hash(ops.JujuVersion('3.6.0'))


def test_supports_open_port_on_k8s():
    assert ops.JujuVersion('3.0.3').supports_open_port_on_k8s
    assert ops.JujuVersion('3.3.0').supports_open_port_on_k8s
    assert not ops.JujuVersion('3.0.2').supports_open_port_on_k8s
    assert not ops.JujuVersion('2.9.30').supports_open_port_on_k8s


def test_supports_exec_service_context():
    assert not ops.JujuVersion('2.9.30').supports_exec_service_context
    assert ops.JujuVersion('4.0.0').supports_exec_service_context
    assert not ops.JujuVersion('3.0.0').supports_exec_service_context
    assert not ops.JujuVersion('3.1.5').supports_exec_service_context
    assert ops.JujuVersion('3.1.6').supports_exec_service_context
    assert not ops.JujuVersion('3.2.0').supports_exec_service_context
    assert ops.JujuVersion('3.2.2').supports_exec_service_context
    assert ops.JujuVersion('3.3.0').supports_exec_service_context
    assert ops.JujuVersion('3.4.0').supports_exec_service_context


@pytest.mark.parametrize(
    'version,has_support',
    [
        ('3.1-beta6', False),
        ('3.1-rc1', False),
        ('3.2-beta1', False),
        ('3.2-rc1', False),
        ('3.3-beta1', True),
    ],
)
def test_supports_exec_service_context_prerelease(version: str, has_support: bool):
    assert ops.JujuVersion(version).supports_exec_service_context == has_support


@pytest.mark.parametrize(
    'version,has_support',
    [
        ('2.9.50', False),
        ('3.3.6', False),
        ('3.4.0', True),
        ('3.4.1', True),
        ('4.0.0', True),
    ],
)
def test_supports_pebble_log_forwarding(version: str, has_support: bool):
    assert ops.JujuVersion(version).supports_pebble_log_forwarding is has_support


def test_has_pebble_identities():
    assert ops.JujuVersion('3.6.4').supports_pebble_identities
    assert not ops.JujuVersion('3.6.3').supports_pebble_identities


def test_has_pebble_metrics():
    assert ops.JujuVersion('3.6.4').supports_pebble_metrics
    assert not ops.JujuVersion('3.6.3').supports_pebble_metrics


@pytest.mark.parametrize(
    'invalid_version',
    [
        'xyz',
        'foo.bar',
        'foo.bar.baz',
        'dead.beef.ca.fe',
        # The major version is too long.
        '1234567890.2.1',
        # Two periods next to each other.
        '0.2..1',
        # Tag comes after period.
        '1.21.alpha1',
        # No patch number but a tag is present.
        '1.21-alpha',
        # Non-numeric string after the patch number.
        '1.21-alpha1beta',
        # Tag duplication.
        '1.21-alpha-dev',
        # Underscore in a tag.
        '1.21-alpha_dev3',
        # Non-numeric string after the patch number.
        '1.21-alpha123dev3',
    ],
)
def test_parsing_errors(invalid_version: str):
    with pytest.raises(RuntimeError):
        ops.JujuVersion(invalid_version)


@pytest.mark.parametrize(
    'a,b,expected',
    [
        ('1.0.0', '1.0.0', True),
        ('01.0.0', '1.0.0', True),
        ('10.0.0', '9.0.0', False),
        ('1.0.0', '1.0.1', False),
        ('1.0.1', '1.0.0', False),
        ('1.0.0', '1.1.0', False),
        ('1.1.0', '1.0.0', False),
        ('1.0.0', '2.0.0', False),
        ('1.2-alpha1', '1.2.0', False),
        ('1.2-alpha2', '1.2-alpha1', False),
        ('1.2-alpha2.1', '1.2-alpha2', False),
        ('1.2-alpha2.2', '1.2-alpha2.1', False),
        ('1.2-beta1', '1.2-alpha1', False),
        ('1.2-beta1', '1.2-alpha2.1', False),
        ('1.2-beta1', '1.2.0', False),
        ('1.2.1', '1.2.0', False),
        ('2.0.0', '1.0.0', False),
        ('2.0.0.0', '2.0.0', True),
        ('2.0.0.0', '2.0.0.0', True),
        ('2.0.0.1', '2.0.0.0', False),
        ('2.0.1.10', '2.0.0.0', False),
    ],
)
def test_equality(a: str, b: str, expected: bool):
    assert (ops.JujuVersion(a) == ops.JujuVersion(b)) == expected
    assert (ops.JujuVersion(a) == b) == expected


@pytest.mark.parametrize(
    'a,b,expected_strict,expected_weak',
    [
        ('1.0.0', '1.0.0', False, True),
        ('01.0.0', '1.0.0', False, True),
        ('10.0.0', '9.0.0', False, False),
        ('1.0.0', '1.0.1', True, True),
        ('1.0.1', '1.0.0', False, False),
        ('1.0.0', '1.1.0', True, True),
        ('1.1.0', '1.0.0', False, False),
        ('1.0.0', '2.0.0', True, True),
        ('1.2-alpha1', '1.2.0', True, True),
        ('1.2-alpha2', '1.2-alpha1', False, False),
        ('1.2-alpha2.1', '1.2-alpha2', False, False),
        ('1.2-alpha2.2', '1.2-alpha2.1', False, False),
        ('1.2-beta1', '1.2-alpha1', False, False),
        ('1.2-beta1', '1.2-alpha2.1', False, False),
        ('1.2-beta1', '1.2.0', True, True),
        ('1.2.1', '1.2.0', False, False),
        ('2.0.0', '1.0.0', False, False),
        ('2.0.0.0', '2.0.0', False, True),
        ('2.0.0.0', '2.0.0.0', False, True),
        ('2.0.0.1', '2.0.0.0', False, False),
        ('2.0.1.10', '2.0.0.0', False, False),
        ('2.10.0', '2.8.0', False, False),
    ],
)
def test_comparison(a: str, b: str, expected_strict: bool, expected_weak: bool):
    assert (ops.JujuVersion(a) < ops.JujuVersion(b)) == expected_strict
    assert (ops.JujuVersion(a) <= ops.JujuVersion(b)) == expected_weak
    assert (ops.JujuVersion(b) > ops.JujuVersion(a)) == expected_strict
    assert (ops.JujuVersion(b) >= ops.JujuVersion(a)) == expected_weak
    # Implicit conversion.
    assert (ops.JujuVersion(a) < b) == expected_strict
    assert (ops.JujuVersion(a) <= b) == expected_weak
    assert (b > ops.JujuVersion(a)) == expected_strict
    assert (b >= ops.JujuVersion(a)) == expected_weak
