# Getting started

## Install Flipper

You need [Python](https://www.python.org/downloads/) 3.13 or newer and
[Git](https://git-scm.com/downloads). Open a terminal, which is PowerShell on Windows, in the folder
that is to hold Flipper, and run these lines one by one. The first makes a folder `flipper` there,
the second goes into it, and the others install what Flipper needs inside it:

=== "Windows PowerShell"

    ```powershell
    git clone https://github.com/quangshuynh/flipper.git
    cd flipper
    py -m venv .venv
    .\.venv\Scripts\Activate.ps1
    python -m pip install -r requirements.txt
    ```

=== "macOS / Linux"

    ```bash
    git clone https://github.com/quangshuynh/flipper.git
    cd flipper
    python3 -m venv .venv
    source .venv/bin/activate
    python -m pip install -r requirements.txt
    ```

If Windows refuses the fourth line, go on [below](#windows-refuses-to-run-the-script) and not with
the fifth. On macOS and Linux, `python3` can be older than the Python that you installed. Name yours
then, as in `python3.13 -m venv .venv`.

No account, key, or setting is needed for anything on this page.

### Windows refuses to run the script

Windows may answer the line with `Activate.ps1` that "running scripts is disabled on this system".
All that this script does is to make `python` stand for the one in the folder `.venv`. There are two
ways on:

- **Do without it.** This always works. In the Flipper folder, write `.\.venv\Scripts\python.exe`
  wherever a page says `python`, and `.\.venv\Scripts\python.exe -m uvicorn` wherever it says
  `uvicorn`. The fifth line above is then this one:

    ```powershell
    .\.venv\Scripts\python.exe -m pip install -r requirements.txt
    ```

- **Allow it once and for all.** Run this, answer `Y` if you are asked, and go on with the line that
  was refused:

    ```powershell
    Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
    ```

    From then on, your Windows account runs every script that was written on this computer, and one
    from the internet only if a publisher that you trust has signed it.

### Install it without Git

Flipper also comes as a ZIP file. On <https://github.com/quangshuynh/flipper>, choose **Code**, then
**Download ZIP**, and unpack it. Open the terminal in the unpacked folder that holds `main.py`, and
begin with the third line above. A [newer version](#update-without-git) comes the same way.

## Look around first

```bash
python main.py demo serve
```

This opens Flipper at `http://127.0.0.1:8001` with invented records: 18 items, 5 possible purchases,
and 9 sales. Your own records are not touched. The [demo guide](guides/demo.md) walks through it.

## Start with your own records

```bash
uvicorn web.app:app
```

Open `http://127.0.0.1:8000`. The first start creates an empty database,
`data/flipper_inventory.db`, and only this computer can open the page. Then:

1. **Add something you own.** [Add an item](guides/acquisition.md#add-an-item) with what you paid.
   Only the title is required, and you can fill in the rest later.
2. **Describe it.** Choose the category on the **Details** tab, and Flipper asks what buyers of such
   a thing ask. See [Hardware details](guides/hardware-details.md).
3. **Find out what it is worth.** Look up what similar ones sold for, and enter the prices on the
   **Research** tab. See [Prices and values](guides/prices-and-values.md).
4. **Set a price.** Choose the fees of your marketplace once, and the **Pricing** tab shows what
   every price would leave you. See [Pricing and fees](guides/pricing-and-fees.md).
5. **List it and sell it.** The **Listing text** tab writes a draft for you to copy, and the
   **Selling** tab keeps the listings, the offers, and the sale.
6. **Back up** under **Settings**, **Your data**. See [Your data](guides/data-export.md).

Do you want to know what to pay for something before you buy it? Start with a [possible
purchase](guides/possible-purchases.md) instead. Do you already have records on another computer?
[Bring them along](guides/data-export.md#move-to-another-computer) before you start here.

### Start Flipper again

On another day, open a terminal, and go into the Flipper folder with `cd`, as in
`cd C:\Users\you\flipper`. Activate the virtual environment as you did when you installed Flipper,
and start it:

=== "Windows PowerShell"

    ```powershell
    .\.venv\Scripts\Activate.ps1
    uvicorn web.app:app
    ```

=== "macOS / Linux"

    ```bash
    source .venv/bin/activate
    uvicorn web.app:app
    ```

On Windows, this one line in the same folder does it as well, and also where the [script is
refused](#windows-refuses-to-run-the-script):

```powershell
.\.venv\Scripts\python.exe -m uvicorn web.app:app
```

Flipper runs until you press Ctrl+C or close that window.

Run the commands of the [command line](reference/cli.md) in the same folder. In another one they do
not find your records, unless `FLIPPER_DATA_DIR` says where these are. A command that creates a new,
empty database instead says so and prints its full path.

### Where your records are

The page **Your data** under **Settings** names the database that is open and the folder of your
attached files. Set `FLIPPER_DATA_DIR` to keep both in another folder (see
[Configuration](reference/configuration.md#storage-locations)). Flipper does not move them for you:
stop it and copy both there first, or it starts with a new, empty database.

### Install a newer version

Stop Flipper with Ctrl+C. In the Flipper folder, with the virtual environment activated as always,
fetch the newest version and what it needs:

```bash
git pull
python -m pip install -r requirements.txt
```

`git pull` prints a line like `Updating 2dfa427..23417a0`. The first of the two codes stands for the
version that you had. Write it down in case you want it back.

The first start of a newer version, or its first command, brings your records up to date. Before it
changes anything, Flipper keeps a copy of the database as it was, in the same folder. The copy is
named after the old version of the database, for example `flipper_inventory.before-upgrade-v15.db`,
and Flipper says where it is, in the window in which you started it. If there is no room for the
copy, or if the upgrade fails, nothing is changed.

An older version cannot open the upgraded records, so this copy is your [way
back](operations/troubleshooting.md#i-want-to-go-back-to-an-older-version). Flipper never overwrites
or deletes it. Delete it yourself once you are sure that you stay with the new version. It holds no
attached files, because an upgrade does not touch them. A [backup](guides/data-export.md) from
before the update has everything and can lie on another drive, so it is still a good idea.

#### Update without Git

If you unpacked a ZIP file, download it again, unpack it into another folder, and install that one
like the first. Stop the old Flipper, and copy the folders `data` and `backups` and the file `.env`
from the old folder into the new one, as far as there are any. They hold your records, the backups
that you made, and your settings. Then start the new one, and look whether everything is there.

Nothing changes in the old folder, so keep it for a while: it is your way back. If
`FLIPPER_DATA_DIR` keeps your records in another folder, there is nothing to copy but `.env`. Both
versions then use the same records, and the copy described above is the way back.

### Sign in, and use your phone

By default there is no password, and only this computer is answered. To require one, create a
password hash and a session secret with `python main.py auth hash-password` and `python main.py auth
session-secret`, and set both. [Web security](operations/web-security.md) explains this and what has
to be done before Flipper may be reached from the internet. To open Flipper on a phone in your home
network, run `python main.py web lan`; see [Phone access](guides/phone-access.md).

## Analyze a file of listings

`python main.py` reads `data/listings.json`, a file of listings for used computers. It is a JSON
array of objects with an ID, title, description, asking price, URL, location, and optional distance,
or an object of the form `{"listings": [...]}`. Other shapes, such as an object without a `listings`
array, and invalid JSON are rejected with an error that names the file, and nothing is written. `[]`
and `{"listings": []}` are valid empty feeds. The file that comes with Flipper is safe to try. See
[Analyze exported listings](guides/analysis.md) before using your own.

## Optional connections

[Configuration](reference/configuration.md) describes how to connect the [eBay
search](guides/ebay-discovery.md), your [eBay seller account](guides/ebay.md), an AI service for the
analysis above, and Discord. Never commit `.env` or a token.
