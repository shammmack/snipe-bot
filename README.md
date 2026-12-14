# Snipe Bot

Watches eBay UK and Vinted UK for listings priced well below their usual price and posts them to
Discord, with a separate bot and channel per category (PC parts, consoles, clothes, ...).

Each site runs on its own timer, and either can run without the other: Vinted works with no keys,
eBay switches on once `EBAY_CLIENT_ID` and `EBAY_CLIENT_SECRET` are set.

**Vinted** has no public API. The bot loads the same category pages a browser does (newest first, one
page per category per check, with a pause between them) and reads the listings from the page data.
Prices include Vinted's buyer protection fee plus an estimated postage cost (`vinted_buy_postage`).
If Vinted changes its site, the log says "Vinted page layout changed" and that part needs updating.

- **Every 24h:** fetches the last 48h of listings for everything on the watchlist, then works out
  each item's usual price (median, with junk and outliers removed).
- **Every 30s:** one combined search for newly listed items. Each listing is sorted back to its item;
  if it's at least `discount_pct` under the usual price and the estimated profit is at least `min_profit`,
  it's posted to that item's category channel.

Every item has two usual prices, one for **new** and one for **used** listings, and each listing is
compared with the one for its condition. **Faulty** listings (eBay "For parts or not working", or titles
with words like faulty / damaged / not working) are ignored completely.

Edit `watchlist.yaml` to change items, categories and thresholds.

## Watchlist vs product file
- **`watchlist.yaml`** says what to search for.
- **`products.yaml`** says what things sell for (`sell_new` / `sell_used`). Where a product has a sell
  price, the bot judges flips against it; where it's blank, it uses the usual price from recent listings.

The bot also keeps a **product list** of everything it has seen, in its database (never deleted). For
clothes it keeps each distinct listing title as an "unsorted title", so they can be turned into specific
products (e.g. "Ralph Lauren Harrington Jacket"). Two days after first starting, and then every 7 days, it
sends this list as a CSV in a DM from the product list bot.

**Saved to GitHub as it grows:** with `GITHUB_TOKEN` and `GITHUB_REPO` set, the bot saves the product
list as `products.csv` on the `product-list` branch of the repo every 15 minutes when something new was
added (and at least daily). It never writes to `main`, because every change there redeploys the bot.
To make the token: GitHub → Settings → Developer settings → Personal access tokens → **Fine-grained
tokens** → Generate new token → Repository access: **Only select repositories** → snipe-bot →
Permissions → **Contents: Read and write** → Generate. Put it in Railway as `GITHUB_TOKEN`, and set
`GITHUB_REPO` to `owner/snipe-bot`.

**Weekly routine:** download the CSV from the DM and send it to Claude. Claude adds products and sell
price estimates to `products.yaml` and pushes them; Railway redeploys with the new prices.
`python -m bot export` sends the list straight away.

## 1. eBay API keys (free)
1. Sign up at developer.ebay.com, then create a **Production** keyset.
2. eBay asks how you handle "marketplace account deletion" notifications. This bot stores no eBay
   user data, so choose the option to apply for an exemption.
3. Copy the **App ID** to `EBAY_CLIENT_ID` and the **Cert ID** to `EBAY_CLIENT_SECRET`.

## 2. Discord bots (they DM you)
Each category can have its own bot, so deals arrive in separate DM chats (PC Parts Bot, Console Bot,
Clothes Bot, plus one for the weekly product list). Or make one bot and use it for everything.

For each bot:
1. Go to discord.com/developers/applications, click **New Application**, and name it (e.g. "PC Parts Bot").
2. Open **Bot**, click **Reset Token**, and copy the token. Keep it secret: it controls the bot.
3. Open **OAuth2 → URL Generator**, tick **bot**, open the link at the bottom, and add the bot to a server
   you're in (a private server of your own is fine). A bot can only DM people it shares a server with.

Then:
- Your user ID: in Discord, **Settings → Advanced → Developer Mode** on, then right-click your name →
  **Copy User ID**.
- In that server's **Privacy Settings**, keep **Direct Messages** allowed.

Railway variables:
- `DISCORD_USER_ID`: your user ID
- `DISCORD_BOT_TOKEN_PC`, `DISCORD_BOT_TOKEN_CONSOLES`, `DISCORD_BOT_TOKEN_CLOTHES`,
  `DISCORD_BOT_TOKEN_PRODUCTS`: one token per bot
- or just `DISCORD_BOT_TOKEN` to use one bot for everything (it also fills in any category left blank)

Check it works with `python -m bot test-alert` (Railway: the service's shell), which sends a sample DM from each bot.

## 3. Railway
1. Push this folder to a GitHub repo, then on Railway: New Project → Deploy from GitHub repo.
2. In the service's **Variables**, add the variables from `.env.example`.
3. Add a **Volume** mounted at `/data` and set `DB_PATH=/data/bot.db`, so prices and seen listings
   survive redeploys.
4. Keep it at **1 replica**.

## Commands
```
python -m bot check        # show categories, the combined search and the eBay call budget
python -m bot test-alert   # post a sample message to each category's channel
python -m bot              # run
python -m pytest           # tests
```

## Limits
- eBay gives about 5,000 API calls a day. If the watchlist gets long enough to need several combined
  searches, the bot slows the scan automatically to stay under the limit (`check` shows by how much).
- Auctions are skipped: a current bid isn't a real price.
