"""Whose bot it is: what Groot's connection and its notifications both need to know.

The bot talks to one person, whoever made it in Discord's Developer Portal, so there
is no list of people to keep. A bot made by a team belongs to several, and is refused.
"""

API_URL = "https://discord.com/api/v10"

REFUSED_TOKEN = (
    "Discord refused the bot token. Copy it again from discord.com/developers: "
    "your application → Bot → Reset Token"
)
TEAM_OWNED = (
    "this bot belongs to a Discord team, so Groot can't tell which of you to answer. "
    "Make one under your own account"
)


def not_invited(application_id: str) -> str:
    """Discord lets a bot message only people it shares a server with."""
    return (
        "Discord won't let the bot message you yet. Add it to a server you are in (a private "
        "one of your own will do), and allow direct messages there: "
        f"https://discord.com/oauth2/authorize?client_id={application_id}"
        "&scope=bot+applications.commands&permissions=0"
    )
