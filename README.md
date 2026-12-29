# CacheWarmer

**Go for lunch, sit through your meetings, come back to your Prime session hours later and your next message still costs cents!**

Claude only keeps your session's cache for an hour. After that your next message has to pay for the whole session all over again, which is $2.40 for a session of 300,000 tokens on Opus 5.6, just because you stepped away... CacheWarmer sends the session one tiny message before each hour is up, for about 6 cents, so it's still warm when you're back and you just carry on from where you stopped.

It's FREE and open source, for [Prime Agent](https://github.com/PrimeIntellect-ai/prime-agent) on Windows, macOS and Linux.

![The CacheWarmer window: five sessions with their model, context, time idle, next ping and a switch for each](help/images/sessions.png)

## Install

On Windows, paste this into PowerShell:

```powershell
irm https://raw.githubusercontent.com/alts-agency/cachewarmer/main/install.ps1 | iex
```

On a Mac or on Linux, paste this into a terminal:

```sh
curl -fsSL https://raw.githubusercontent.com/alts-agency/cachewarmer/main/install.sh | sh
```

It'll ask you one question, about Claude's 1-hour cache, and tell you what that costs. Say yes, restart the computer whenever it suits you, and the sessions you open from then on are kept warm. Click the icon in your tray to see all of them, and when you want to update CacheWarmer in future, paste the same line again. There are also [other ways to install it, and how to remove it](help/install.md).

## What you can do with it

- **Leave a session for hours and don't pay for it twice.** The tiny messages are paid from your own account, so CacheWarmer goes by your real prices and stops by itself before they add up to more than coming back late would cost you.
- **Pick which sessions stay warm.** Each one has its own switch, and when you're going to sleep, one click pauses all of them until the morning.
- **See what it actually saved you.** `Costs` shows it folder by folder, right next to what you spent there.
- **Keep working the way you do now.** A session that's busy gets no message, and there's no account to make and no server to run.

![The Costs view: five folders, what each spent and what warming saved, with the total at the foot](help/images/costs.png)

## Guides

| To do this | Read |
|---|---|
| Install by hand, check that all works, remove it | [Install](help/install.md) |
| Read the window, switch and pause | [The window](help/window.md) |
| See when a session is kept warm, and how the savings are counted | [How it works](help/how-it-works.md) |
| Change a setting, or show a second computer in the same window | [Settings](help/settings.md) |
| Let your sessions work towards a goal by themselves for hours | [Tools for leads](help/lead-tools.md) |
| See what it sends and stores, or report a security problem | [Security](SECURITY.md) |

Made by [Alts Agency](https://alts.agency). [MIT licence](LICENSE). The icon is from [Phosphor Icons](https://phosphoricons.com).
