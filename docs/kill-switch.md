# Kill switch

How to cut Groot off from your accounts, then stop it.

## Cut off access

These four steps cut Groot off from your mail, calendar and model. Do them in order.

1. **Delete the Gmail forwarding filters** in your real account, so no new mail
   reaches the assistant's account.
2. **Remove the calendar share** from your real calendar (Settings → your calendar →
   Share with specific people).
3. **Revoke the app** at <https://myaccount.google.com/permissions> while signed in to
   the assistant's account, then delete `google-token.json` from Groot's data folder
   (`~/.groot` by default).
4. **Revoke the model's access**, whichever you use:

   | Model | How |
   | --- | --- |
   | Anthropic API | Delete the key in the [Anthropic Console](https://console.anthropic.com/). If you used `ant auth login`, run `ant auth logout`. |
   | ChatGPT plan | Run `uv run groot chatgpt-logout`, which revokes Groot's sign-in. |
   | Claude plan (OCP) | Revoke the token and [remove OCP](ocp.md#removing-it). |
   | OpenAI API or another server | Delete the key with that provider. |

## Stop the service

| Running with | Stop it |
| --- | --- |
| Mac helper | **Quit Groot** in its menu, and turn off **Open at Login** |
| launchd | `launchctl bootout gui/$(id -u)/io.groot.agent` |
| Linux installer | `systemctl --user disable --now groot.service groot-voice.service groot-ocp.service` |
| Docker | `docker compose -f deploy/docker/compose.yaml down` |

## Remove what else you connected

- **MCP servers you added**: revoke each token with its provider, then run
  `uv run groot mcp remove NAME`.
- **Discord**: delete the application at <https://discord.com/developers/applications>,
  or reset its token under **Bot**. Either cuts Groot off at once. The messages stay in
  Discord until you delete them there.
