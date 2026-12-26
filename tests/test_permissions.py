import pytest

from groot.domain.permissions import Decision, PermissionLevel, RunState, decide


@pytest.mark.parametrize(
    ("level", "tainted", "expected"),
    [
        (PermissionLevel.READ, False, Decision.ALLOW),
        (PermissionLevel.READ, True, Decision.ALLOW),
        (PermissionLevel.PRIVATE_WRITE, False, Decision.ALLOW),
        (PermissionLevel.PRIVATE_WRITE, True, Decision.ALLOW),
        (PermissionLevel.LOCAL_CONTROL, False, Decision.ALLOW),
        (PermissionLevel.LOCAL_CONTROL, True, Decision.ALLOW),
        (PermissionLevel.REVERSIBLE_WRITE, False, Decision.CONFIRM),
        (PermissionLevel.REVERSIBLE_WRITE, True, Decision.CONFIRM),
        (PermissionLevel.IRREVERSIBLE_WRITE, False, Decision.CONFIRM),
        (PermissionLevel.IRREVERSIBLE_WRITE, True, Decision.CONFIRM),
        (PermissionLevel.PHYSICAL, False, Decision.CONFIRM),
        # Shown in full and confirmed, whatever else was read.
        (PermissionLevel.PHYSICAL, True, Decision.CONFIRM),
    ],
)
def test_policy(level: PermissionLevel, tainted: bool, expected: Decision) -> None:
    # Arrange
    state = RunState(read_untrusted=tainted)

    # Act
    decision = decide(level, state)

    # Assert
    assert decision is expected


@pytest.mark.parametrize(
    ("level", "tainted", "expected"),
    [
        (PermissionLevel.READ, True, Decision.ALLOW),
        (PermissionLevel.PRIVATE_WRITE, False, Decision.ALLOW),
        (PermissionLevel.PRIVATE_WRITE, True, Decision.IF_ASKED),
        (PermissionLevel.IRREVERSIBLE_WRITE, True, Decision.CONFIRM),
    ],
)
def test_a_server_that_changes_things_only_when_asked(
    level: PermissionLevel, tainted: bool, expected: Decision
) -> None:
    # Arrange
    state = RunState(read_untrusted=tainted)

    # Act
    decision = decide(level, state, asked_only=True)

    # Assert
    assert decision is expected
