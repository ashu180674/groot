import pytest

from groot.agent.speech import SpokenReply, reaction_in


def stream(reply: SpokenReply, text: str, piece: int = 4) -> None:
    for start in range(0, len(text), piece):
        reply.feed(text[start : start + piece])


def test_each_sentence_goes_out_once_it_is_complete() -> None:
    # Arrange
    said: list[str] = []
    reply = SpokenReply(said.append, may_stay_quiet=False)

    # Act
    stream(reply, "You have two meetings. The first is at 3.5 hours from now")

    # Assert
    assert said == ["You have two meetings."]


def test_the_rest_goes_out_when_the_turn_ends() -> None:
    # Arrange
    said: list[str] = []
    reply = SpokenReply(said.append, may_stay_quiet=False)
    text = "You have two meetings. The first is at 10.\n- Standup\nDone"
    stream(reply, text)

    # Act
    whole = reply.finish(text)

    # Assert
    assert whole
    assert said == ["You have two meetings.", "The first is at 10.", "- Standup", "Done"]


def test_a_short_reply_goes_out_whole_at_the_end() -> None:
    # Arrange
    said: list[str] = []
    reply = SpokenReply(said.append, may_stay_quiet=False)
    stream(reply, "Done.")

    # Act
    whole = reply.finish("Done.")

    # Assert
    assert whole
    assert said == ["Done."]


@pytest.mark.parametrize("text", ["[quiet]Opened YouTube. It plays now.", "  [QUIET] Opened."])
def test_a_reply_marked_quiet_after_a_step_is_held_back(text: str) -> None:
    # Arrange
    said: list[str] = []
    reply = SpokenReply(said.append, may_stay_quiet=True)
    stream(reply, text, piece=2)

    # Act
    whole = reply.finish(text)

    # Assert
    assert not whole
    assert said == []


def test_a_turn_that_did_not_stream_is_left_to_the_client() -> None:
    # Arrange
    said: list[str] = []
    reply = SpokenReply(said.append, may_stay_quiet=False)

    # Act
    whole = reply.finish("Done.")

    # Assert
    assert not whole
    assert said == []


@pytest.mark.parametrize(
    "text",
    ["[quiet]: The sky is blue. Air scatters it.", "[quiet] The sky is blue. Air scatters it."],
)
def test_a_mark_that_cannot_keep_it_quiet_is_dropped_and_the_reply_streams(text: str) -> None:
    # Arrange
    said: list[str] = []
    reply = SpokenReply(said.append, may_stay_quiet=False)
    stream(reply, text, piece=3)

    # Act
    whole = reply.finish(text)

    # Assert
    assert whole
    assert said == ["The sky is blue.", "Air scatters it."]


def test_a_reply_with_a_request_queued_behind_it_is_held_back() -> None:
    # Arrange
    said: list[str] = []
    queued = False
    reply = SpokenReply(said.append, may_stay_quiet=False, held=lambda: queued)
    reply.feed("Opened")
    queued = True

    # Act
    stream(reply, " Notes. It is empty.")
    whole = reply.finish("Opened Notes. It is empty.")

    # Assert
    assert not whole
    assert said == []


def test_a_reply_already_being_said_goes_on_when_a_request_is_queued() -> None:
    # Arrange
    said: list[str] = []
    queued = False
    reply = SpokenReply(said.append, may_stay_quiet=False, held=lambda: queued)
    reply.feed("Opened Notes. ")
    queued = True

    # Act
    reply.feed("It is empty.")
    whole = reply.finish("Opened Notes. It is empty.")

    # Assert
    assert whole
    assert said == ["Opened Notes.", "It is empty."]


def test_only_the_answer_is_said_when_something_was_written_before_it() -> None:
    # Arrange
    said: list[str] = []
    reply = SpokenReply(said.append, may_stay_quiet=False)
    stream(reply, "It is sunny.")

    # Act
    whole = reply.finish("Let me see.It is sunny.")

    # Assert
    assert whole
    assert said == ["It is sunny."]


@pytest.mark.parametrize(
    "text",
    [
        "[not for me]",
        "[Not for me]\nThey are on a call. Really.",
        "They are on a call. [not for me]",
    ],
)
def test_nothing_is_said_to_words_meant_for_someone_else(text: str) -> None:
    # Arrange
    said: list[str] = []
    reply = SpokenReply(said.append, may_stay_quiet=False, overhearing=True)

    # Act
    stream(reply, text)
    whole = reply.finish(text)

    # Assert
    assert not whole
    assert said == []


@pytest.mark.parametrize(
    ("text", "emoji"),
    [
        ("[not for me] 😄", "😄"),
        ("[Not for me]\n❤️", "❤️"),
        ("[not for me] 👨‍💻", "👨‍💻"),
        ("[not for me]", ""),
        ("[not for me].", ""),
        ("[not for me] haha 😄", ""),
        ("[not for me] 😄 😄", ""),
        ("[not for me] That was funny.", ""),
    ],
)
def test_other_peoples_talk_gets_one_emoji_and_never_a_word(text: str, emoji: str) -> None:
    # Act
    got = reaction_in(text)

    # Assert
    assert got == emoji


def test_an_unnamed_follow_up_waits_for_classification() -> None:
    # Arrange
    said: list[str] = []
    reply = SpokenReply(said.append, may_stay_quiet=False, overhearing=True)

    # Act
    stream(reply, "It is sunny. Enjoy")

    # Assert
    assert said == []


def test_an_accepted_follow_up_is_spoken_in_full() -> None:
    # Arrange
    said: list[str] = []
    reply = SpokenReply(said.append, may_stay_quiet=False, overhearing=True)
    text = "It is sunny. Enjoy."
    stream(reply, text)

    # Act
    whole = reply.finish(text)

    # Assert
    assert whole
    assert said == ["It is sunny.", "Enjoy."]


@pytest.mark.parametrize(
    ("again", "left"),
    [
        ("It is sunny. Take a hat.", ["Take a hat."]),
        ("It is sunny. Bring water. Enjoy.", ["Bring water.", "Enjoy."]),
        ("[quiet] It is sunny.", []),
        ("Let me look.\nIt is sunny. Take a hat.", ["Take a hat."]),
    ],
)
def test_a_reply_written_again_goes_on_from_what_was_said(again: str, left: list[str]) -> None:
    # Arrange: the connection was lost after "Take a h".
    said: list[str] = []
    reply = SpokenReply(said.append, may_stay_quiet=False)
    stream(reply, "It is sunny. Take a h")

    # Act
    whole = reply.finish(again)

    # Assert
    assert whole
    assert said == ["It is sunny.", *left]


def test_a_reply_written_again_in_other_words_is_left_to_the_client() -> None:
    # Arrange
    said: list[str] = []
    reply = SpokenReply(said.append, may_stay_quiet=False)
    stream(reply, "It is sunny. Take a h")

    # Act
    whole = reply.finish("It will rain. Stay in.")

    # Assert
    assert not whole
    assert said == ["It is sunny."]


def test_a_reply_the_user_asked_not_to_hear_is_never_said() -> None:
    # Arrange
    said: list[str] = []
    text = "[silent] Free after 3 today."
    reply = SpokenReply(said.append, may_stay_quiet=False)
    stream(reply, text, piece=2)

    # Act
    whole = reply.finish(text)

    # Assert
    assert not whole
    assert said == []
