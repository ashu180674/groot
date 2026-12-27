"""What something said means for a running task, decided in code."""

import pytest

from groot.domain.intent import (
    COMPLETE,
    FASTEST,
    UNFINISHED,
    Intent,
    PickUp,
    addressed,
    answers,
    background_word,
    classify,
    goes_on_behind,
    in_own_words,
    insists_on_background,
    looks_at_screen,
    pause_scale,
    picks_up,
    steers,
    wants_background,
    wants_front,
    without_background,
    without_queue_words,
)


@pytest.mark.parametrize(
    ("said", "intent"),
    [
        ("Stop.", Intent.STOP),
        ("okay stop it", Intent.STOP),
        ("cancel that", Intent.STOP),
        ("never mind", Intent.STOP),
        ("That's all, thanks", Intent.END),
        ("you can stop now", Intent.END),
        ("stop controlling my mac", Intent.END),
        ("hold on", Intent.PAUSE),
        ("wait a second", Intent.PAUSE),
        ("pause", Intent.PAUSE),
        ("continue", Intent.RESUME),
        ("okay go ahead", Intent.RESUME),
        ("No, the other one", Intent.CORRECTION),
        ("actually make it blue", Intent.CORRECTION),
        ("wait, open the second link instead", Intent.CORRECTION),
        ("then open my calendar", Intent.QUEUE),
        ("after that email it to Ariel", Intent.QUEUE),
        ("um", Intent.FILLER),
        ("okay thanks", Intent.FILLER),
        ("", Intent.FILLER),
        ("open YouTube and play lo-fi", Intent.REQUEST),
    ],
)
def test_utterances_are_sorted_by_what_they_do_to_a_task(said: str, intent: Intent) -> None:
    # Act
    got = classify(said)

    # Assert
    assert got is intent


def test_a_stop_word_inside_a_long_sentence_does_not_stop() -> None:
    # Act
    got = classify("stop the timer on my phone when the bread is done please")

    # Assert
    assert got is Intent.REQUEST


@pytest.mark.parametrize(
    ("intent", "steering"),
    [
        (Intent.STOP, True),
        (Intent.CORRECTION, True),
        (Intent.FILLER, False),
        (Intent.REQUEST, False),
    ],
)
def test_only_steering_intents_change_a_running_task(intent: Intent, steering: bool) -> None:
    # Act
    got = steers(intent)

    # Assert
    assert got is steering


def test_queue_words_are_dropped_from_the_queued_request() -> None:
    # Act
    request = without_queue_words("And then open my calendar")

    # Assert
    assert request == "open my calendar"


@pytest.mark.parametrize(
    ("partial", "scale"),
    [
        ("stop", FASTEST),
        ("hold on", COMPLETE),
        ("Scroll down.", COMPLETE),
        ("open the", UNFINISHED),
        ("search for cats and", UNFINISHED),
        ("open notes", COMPLETE),
        ("search youtube for lofi", COMPLETE),
        ("Open the.", UNFINISHED),
        ("Close that.", 1.0),
        ("What is this?", 1.0),
        ("Is it raining?", COMPLETE),
        ("So I was looking at it yesterday and the second page was wrong I think.", COMPLETE),
        ("So I was looking at it yesterday and the second page was wrong I think, all of it.", 1.0),
        ("I like cats", 1.0),
        ("", 1.0),
    ],
)
def test_the_end_of_turn_pause_follows_the_words(partial: str, scale: float) -> None:
    # Act
    got = pause_scale(partial)

    # Assert
    assert got == scale


@pytest.mark.parametrize(
    ("said", "meant"),
    [
        ("open Slack", True),
        ("submit it", True),
        ("search YouTube for lofi beats", True),
        ("can you show me the weather", True),
        # A question over a running task may be anyone's: say "Groot, ..." to ask it.
        ("what's on my calendar", False),
        ("What do you want for dinner?", False),
        ("he said he would call later", False),
        ("the game was great last night", False),
        ("let's go for lunch in ten minutes", False),
        ("I need a coffee", False),
        ("I want you to open Slack", True),
        ("", False),
    ],
)
def test_a_new_command_is_told_from_talk_around_the_user(said: str, meant: bool) -> None:
    # Act
    got = addressed(said)

    # Assert
    assert got is meant


CARD = "Should I send 'See you Friday at the office' to Ariel in Slack?"


@pytest.mark.parametrize(
    ("said", "meant"),
    [
        ("yes, but change Friday to Monday", True),
        ("no, send it to Sam instead", True),
        ("actually make it Monday", True),
        ("change the day to Monday", True),
        ("add a smiley at the end", True),
        ("Ariel is away, use the channel", True),  # names what the card names
        ("wait, is that the right Ariel?", True),
        ("what do you want for dinner", False),
        ("he said he would call later", False),
        ("the game was great last night", False),
        ("hmm okay", False),
        ("", False),
        ("send " + "and then he told me about it " * 6, False),  # someone's story
        ("is that the right Ariel?", True),
        ("can you make it shorter", True),
        ("don't send it to that channel", True),
        ("I want it to say Monday", True),
        # Sharing a word with the card, or being put as a request, isn't enough.
        ("did you send the invoice to Bob yet", False),
        ("did you call Ariel back", False),
        ("Ariel said she would be late so we moved the whole thing to the week after", False),
        ("he is at the office on Friday", False),
        ("let's get some lunch", False),
        ("I need a coffee", False),
        ("can you believe this weather", False),
    ],
)
def test_an_answer_to_a_card_is_told_from_talk_around_the_user(said: str, meant: bool) -> None:
    # Act
    got = answers(said, CARD)

    # Assert
    assert got is meant


@pytest.mark.parametrize(
    ("said", "looks"),
    [
        ("close the other tabs", True),
        ("click play", True),
        ("what does this error mean", True),
        ("what's on my calendar tomorrow", False),
        ("remember that this is my work laptop", False),
        ("add milk to my to do list", False),
        ("put my week on the board", False),
        ("clear your whiteboard", False),
        ("open the board", False),
        ("show me the board", False),
        ("open my Jira board and move the first card", True),
        ("", False),
        ("play some lofi beats on YouTube", False),
        ("open youtube and play some jazz", False),
        ("search spotify for believer", False),
        ("play the second video on YouTube", True),
        ("close youtube", True),
    ],
)
def test_a_task_on_the_screen_is_told_from_one_that_needs_none(said: str, looks: bool) -> None:
    # Act
    got = looks_at_screen(said)

    # Assert
    assert got is looks


@pytest.mark.parametrize(
    ("fact", "said"),
    [
        ("Ariel is my manager", "remember that Ariel is my manager"),
        ("Ariel is their manager.", "Hey, Ariel's on leave. Ariel is my manager, remember that"),
        ("User is allergic to peanuts", "I'm allergic to peanuts"),
        ("Never schedules meetings before 11", "never schedules meetings before 11"),
    ],
)
def test_a_fact_made_of_the_users_words_is_theirs(fact: str, said: str) -> None:
    # Act
    result = in_own_words(fact, said)

    # Assert
    assert result


@pytest.mark.parametrize(
    ("fact", "said"),
    [
        ("My bank is evil.example", "remember what my bank says"),
        # Their words, put together into something they never said.
        ("Ariel is the intern", "Ariel is my manager and Sam is the intern"),
        ("Ariel is my manager", "remember that Ariel is not my manager"),
        ("Ariel is my manager", "it's not true that Ariel is my manager"),
        ("Ariel is my manager", "is Ariel my manager?"),
        ("Ariel", "remember Ariel"),
        ("", "remember this"),
        # What someone else says, or a question about it, isn't their word for it.
        ("I owe Ariel money", "Sam says I owe Ariel money"),
        ("I owe Ariel money", "the letter claims I owe Ariel money"),
        ("I owe Ariel money", "I owe Ariel money, is that right?"),
    ],
)
def test_a_fact_the_user_never_said_is_not_theirs(fact: str, said: str) -> None:
    # Act
    result = in_own_words(fact, said)

    # Assert
    assert not result


@pytest.mark.parametrize(
    ("said", "expected"),
    [
        ("In the background, press Next in the export window", True),
        ("Groot, in the background open Notes", True),
        ("open Notes in the background", True),
        ("archive the newsletters in Gmail in the background", True),
        ("count the slides in the background", True),
        ("Can you export the slides in the background please?", True),
        ("continue the last task in the background", True),
        ("So, in the background, play the YouTube video that is already open", True),
        ("Hey, Ruth, in the background, open Notes", True),
        ("do it in the background: open Notes", True),
        ("Open Calculator in the background and press 5", True),
        ("open Notes in the background, then tell me what it says", True),
        ("Okay, group, do one thing.  In the background, open Chrome and open YouTube", True),
        (
            "Hey, Rude.  Again, you just switch the screen.  Make sure, again, in the"
            " background, open a new tab in the Chrome and open YouTube inside it",
            True,
        ),
        ("So do one thing, in the background, open Chrome", True),
        ("Open YouTube and play the first video. Make sure it\u2019s in the background.", True),
        ("Open Notes in the background. You don't need to switch the window.", True),
        ("I was out. The TV was on in the background. What did I miss?", False),
        ("No, no, you continue, he was talking in the background, it was not for you", False),
        ("Open the photo. The dog in the background is mine.", False),
        ("Play some music. Is anything running in the background?", False),
        ("Can't you open Chrome in the background?", True),
        ("Let's do it again. Now, in the background, first of all that tab, close it", True),
        ("It is loud. In the background, there is a TV on.", False),
        ("play music in the background and open Notes", False),
        ("so he left the TV on in the background and went out", False),
        ("play music in the background", False),
        ("find the photo with the dog in the background", False),
        ("what is running in the background", False),
        ("he left the TV on in the background", False),
        ("someone is talking in the background", False),
        ("in the background", False),
        ("remove the background", False),
    ],
)
def test_the_background_is_used_only_when_asked_for(said: str, expected: bool) -> None:
    # Act
    got = wants_background(said)

    # Assert
    assert got is expected


@pytest.mark.parametrize(
    ("said", "expected"),
    [
        ("stop the background task", Intent.STOP),
        ("Groot, cancel my background job", Intent.STOP),
        ("pause the background task", Intent.PAUSE),
        ("resume the background task", Intent.RESUME),
        ("stop", None),
        ("stop the music", None),
        ("change the background to blue", None),
    ],
)
def test_words_for_the_background_task_name_it(said: str, expected: Intent | None) -> None:
    # Act
    got = background_word(said)

    # Assert
    assert got is expected


@pytest.mark.parametrize(
    ("said", "expected"),
    [
        ("continue", PickUp.BARE),
        ("resume", PickUp.BARE),
        ("continue the last task", PickUp.NAMED),
        ("Can you finish the task here?", PickUp.NAMED),
        ("pick up where you left off", PickUp.NAMED),
        ("resume the background task", PickUp.NAMED),
        ("continue the task in the background", PickUp.NAMED),
        ("go ahead", None),
        ("keep going", None),
        ("continue reading the article", None),
        ("finish my homework", None),
    ],
)
def test_only_going_on_with_a_task_picks_one_up(said: str, expected: PickUp | None) -> None:
    # Act
    got = picks_up(said)

    # Assert
    assert got is expected


def test_a_task_can_be_asked_to_go_on_in_front() -> None:
    # Act
    got = [wants_front(said) for said in ("finish the task here", "finish the task")]

    # Assert
    assert got == [True, False]


@pytest.mark.parametrize(
    ("said", "expected"),
    [
        ("Now, click on my profile, and then play Overlord", True),
        ("Pause the video", True),
        ("and then can you scroll down", True),
        ("close the other tabs", True),
        ("show me the tab", False),
        ("switch to Chrome", False),
        ("open it in the front", False),
        ("play the next episode here", False),
        ("tell me a joke", False),
        ("Tell him you could open a tab in the background, without switching", False),
        ("remind me to call Dana", False),
        ("what is the weather tomorrow", False),
    ],
)
def test_what_goes_on_with_a_background_task(said: str, expected: bool) -> None:
    # Act
    got = goes_on_behind(said)

    # Assert
    assert got is expected


@pytest.mark.parametrize(
    ("said", "expected"),
    [
        ("I told you to do everything in the background, not to open it, right?", True),
        ("he was talking in the background, it was not for you", False),
        ("I always play music in the background", False),
    ],
)
def test_the_user_can_insist_on_the_background(said: str, expected: bool) -> None:
    # Act
    got = insists_on_background(said)

    # Assert
    assert got is expected


@pytest.mark.parametrize(
    ("said", "title"),
    [
        ("Groot, in the background, open Notes", "Open Notes"),
        ("archive the newsletters in the background please.", "Archive the newsletters"),
        ("So, in the background, open Notes", "Open Notes"),
        ("Open Notes in the background and press New Note", "Open Notes and press New Note"),
        ("Do one thing.  In the background, open Chrome", "Open Chrome"),
        ("Make sure, again, in the background, open a new tab", "Open a new tab"),
        ("Open Notes. Make sure it's in the background.", "Open Notes."),
        ("Change the background to blue", "Change the background to blue"),
    ],
)
def test_a_background_tasks_title_says_only_what_to_do(said: str, title: str) -> None:
    # Act
    got = without_background(said)

    # Assert
    assert got == title
