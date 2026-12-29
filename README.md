# Form Bot

A Discord utility bot for moderators. Send a custom questionnaire to any member via DM and collect their answers in a channel of your choice.

## How it works
1. Run `!form @user`. A button opens a popup where you write your questions, one per line, with an optional title (up to 25 questions).
2. The user receives a DM with the questions and an "Answer the questions" button.
3. The button opens popups where they type their answers. Discord allows 5 fields per popup, so questions are shown 5 at a time with a "Next page" button.
4. When finished, the answers are posted as clean embeds in the configured results channel. You get pinged, and the embed shows the user's name and avatar.

## Commands
- `!setup`: the only configuration command. Choose the results channel. Optionally choose a category for block channels and a custom block message. It also creates the `DM-Quarantine` role.
- `!form <user>`: opens the question popup and sends the form to the user.

Both commands require the Manage Server permission.

## Closed DMs
If the bot can't DM the user:
- Their roles are saved and removed, and they get the `DM-Quarantine` role, which hides every channel.
- A private channel is created that only they can see, with the message: "Please, turn on DMs to be in this server." and a button.
- Once they enable DMs and press the button, the form is sent, their roles are restored and the channel is deleted.

Admins, the server owner and users with a role above the bot's can't be quarantined, and you get a notice instead.

## Details
- Data is stored in `data.json`, so buttons keep working after a restart and partial answers are never lost.
- Only the targeted user can answer a form, and only once.
- If the bot can't post in the results channel, the answers are DMed to the moderator who sent the form.
- Required bot permissions: Manage Roles, Manage Channels, Send Messages, Embed Links. Place the bot's role high in the role list. Requires the Message Content intent (enable it in the Developer Portal).

## Setup
1. Create a bot in the Discord Developer Portal and invite it with the `bot` scope and enable the **Message Content Intent**.
2. Put the token in `.env`: `DISCORD_TOKEN=your_token`
3. Install and run:
   ```
   pip install -r requirements.txt
   python bot.py
   ```
4. Run `!setup` in your server.

Built with Python and discord.py 2.4+.
