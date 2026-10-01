# School Inventory

A web app for keeping each department's inventory: IT devices, science equipment and chemicals, art and vocational machinery, PE kit, facilities assets and keys, and library/office items. It runs on one server on the school network; staff use it from any browser, including phones.

- **Departments see only their own items.** Admins see everything.
- **Three kinds of item.**
  - **Assets** are tracked one by one, with a tag, serial number, MAC ID and condition (laptops, microscopes, vans, keys).
  - **Stock** is counted by quantity, in lots with expiry dates and a reorder level (reagents, paint, balls, uniforms, textbooks).
  - **Software licences** have a number of seats.
- **Loans** can go to staff, students or rooms, with due dates and an overdue list. Stock can be lent too, and lost quantities are recorded.
- **QR labels** for A4 or Letter label sheets, or a Brother label printer. A phone camera opens the item's page; a USB barcode scanner types into the search box.
- **Stock-takes (audits):** scan or tick items room by room, count stock, then apply the differences.
- **Maintenance and repairs, disposals, attached files** (photos, invoices, safety data sheets), and a **full change history** for every item.
- **Reports** (low stock, expiring chemicals, overdue loans, repairs, licences, key register, disposals, consumption) as web pages, Excel or CSV.
- **Spreadsheet import** of items, students/staff and bulk loans, with a preview before anything changes.

## Try it on your computer

You need [uv](https://docs.astral.sh/uv/getting-started/installation/).

```bash
uv sync
uv run python manage.py migrate
uv run python manage.py seed_school --demo
uv run python manage.py runserver
```

Open http://localhost:8000.

`seed_school --demo` creates six departments, their categories and rooms, some sample items, students and loans, and these users:

| User | Can do |
|---|---|
| `admin` | Everything, plus the admin settings |
| `it_head` | Head of IT |
| `sci_head` | Head of Science |
| `sci_staff` | Science staff |
| `pe_fac` | Staff in both PE and Facilities |
| `viewer` | Read-only in Science and Admin & Library |

The passwords are printed once when the command runs. Pass `--password something` to choose one password for all of them.

Run the tests with `uv run pytest`.

## Who can do what

People get a role **per department**. One person can be in several departments.

| | Viewer | Staff | Head | Admin |
|---|:-:|:-:|:-:|:-:|
| See items, loans and reports; export | ✓ | ✓ | ✓ | all departments |
| Add/edit items, check out and return, use/receive stock, log repairs, count in stock-takes | | ✓ | ✓ | ✓ |
| Dispose/write off, import spreadsheets, start and close stock-takes | | | ✓ | ✓ |
| Users, departments, categories, rooms (**Admin settings**) | | | | ✓ |

The list of students and staff who can borrow is visible to Staff and above.

To add a user, go to **Admin settings → Users → Add**. Set a username and password, then add one or more department memberships at the bottom of the page. Only admins need "Superuser status". Other users never need "Staff status", which is Django's flag for the admin site.

After 5 wrong passwords in a row, an account is locked for 15 minutes (set `LOGIN_FAILURE_LIMIT` and `LOGIN_LOCKOUT_MINUTES` to change this). To unlock it early, delete its row under **Admin settings → Access attempts**, or run `inventory-manage axes_reset_username <username>`.

## Day-to-day use

- **Find anything.** Scan a label, scan a student card, or type in the box at the top.
- **Add items.** Go to **Items → Add item**. For several identical assets (a class set of Chromebooks), paste one serial number per line into "Adding several identical assets?".
- **Categories and custom fields.** Admins set these up under **Admin settings → Categories**. The *custom fields* list adds fields such as CAS number, ISBN, uniform size or vehicle plate to every item in that category.
- **Lending.** Open the item, then **Check out**, or open a person's page and scan the item. **Loans → Overdue → Group by class** gives a printable list per homeroom.
- **Chemicals.** Receive each delivery as a lot with its expiry date. "Use stock" takes from the lot that expires first and skips expired lots, which you then **write off**.
- **Keys.** Each physical key copy is an asset in the *Keys* category. Checking it out to a member of staff is the key register (**Reports → Key register**).

### Labels

1. **First, give the server a permanent name** (see *Before printing labels* below). The QR code contains that address.
2. Filter the item list (e.g. one category, or *Show only → Label not printed*), then **Export / labels → Print labels**.
3. Choose the sheet type. Use *Skip first N labels* to reuse a partly used sheet.
4. Print from Chrome or Edge at **100% / Actual size**, with margins set to *None* and no headers or footers.
5. Click **Mark these as printed**.

### Stock-takes

1. A head starts a stock-take for the department, or for one room.
2. Staff walk around and scan labels (or tap **✓ Found**) and type counts for stock.
3. The head closes it and can apply the stock differences and mark unfound assets as missing. Items on loan or in repair are never marked missing.

Missing items that are later scanned or marked seen become available again automatically.

### Importing existing spreadsheets

Go to **Import**, choose Items, Students & staff, or Loans, and download the example file to see the columns. Nothing changes until you confirm the preview, and a file with any error row is refused as a whole.

For items, the example is an Excel file built from your own categories (all of them, or one you pick): a column for every custom field, named as on the item form (e.g. `RAM (GB)`), drop-down lists for departments, categories and rooms, and a Guide sheet. Custom field columns can also be named by their key (`ram_gb` or `spec:ram_gb`). The preview lists any column that was not imported.

To bulk-edit items: export them (**Items → Export → Excel**), edit the file, and import it back. Rows are matched by their `tag`.

Each new school year, import the student list from your school's student information system. An admin ticks *"Mark people not in this file as inactive"* so that students who have left drop off the lists. Only admins see this option, because it affects borrowers in every department.

---

## Installing on the school server (Linux)

Tested on Ubuntu with systemd. The app, database and uploaded files all live on this one machine.

### Before printing labels: give the server a permanent address

QR labels contain the server's web address, so it must never change.

- Give the server a **fixed IP**, using a DHCP reservation on your router or firewall.
- Give it a **DNS name** such as `inventory` in your school's DNS or router.
- Staff then open `http://inventory`.

### Install

```bash
# 1. Get the code
sudo git clone <this repository> /opt/it-inventory
cd /opt/it-inventory

# 2. Install uv (once) if the server doesn't have it: https://docs.astral.sh/uv/

# 3. Run the installer. It asks for the server name, IP, school name and time zone.
sudo deploy/install.sh

# 4. Create your admin account
sudo inventory-manage createsuperuser
```

The installer:

- creates a system user `inventory` and the folder `/var/lib/it-inventory` (database, uploads, backups);
- writes the settings to `/etc/it-inventory.env` (see `.env.example` for every option, e.g. `SCHOOL_NAME` shown in the sidebar and `CURRENCY_SYMBOL` for money, default the UAE dirham sign);
- sets up the database, the standard departments and categories, and the services;
- starts the app on **port 80** and a **daily backup** at 18:30.

Handy commands:

```bash
sudo systemctl status it-inventory        # is it running?
sudo journalctl -u it-inventory -f        # logs
sudo inventory-manage <command>           # any manage.py command, e.g. backup_db, createsuperuser
```

To make sure only staff devices can reach it, restrict port 80 to the staff network. For example: `sudo ufw allow from 10.10.0.0/16 to any port 80`.

### Backups and restore

Every evening `backup_db` writes `inventory-YYYYMMDD-HHMMSS.sqlite3.gz` (plus `media-….tar.gz` if files are attached) to `/var/lib/it-inventory/backups`, keeping 30 of each.

- **Copy that folder off the server regularly**, for example with a weekly `rsync` to the NAS. A backup on the same disk doesn't survive a disk failure.
- The backups contain student names, so keep them somewhere private.
- Never back up by copying the live `inventory.sqlite3` file. Always use `backup_db`, which is safe while the app is running.

To restore (practise this once a term):

```bash
sudo systemctl stop it-inventory
cd /var/lib/it-inventory
sudo -u inventory sh -c 'gunzip -c backups/inventory-20260930-183000.sqlite3.gz > inventory.sqlite3'
sudo rm -f inventory.sqlite3-wal inventory.sqlite3-shm
sudo -u inventory tar xzf backups/media-20260930-183000.tar.gz -C /var/lib/it-inventory   # if you have files
sudo systemctl start it-inventory
```

### Updating

```bash
cd /opt/it-inventory && sudo deploy/update.sh
```

The script backs up, pulls the new code, installs packages, migrates the database and restarts the app. Django 5.2 is a long-term-support release with security fixes until April 2028. Update monthly to pick them up.

### Docker instead

```bash
cp .env.example .env        # then edit: SECRET_KEY, ALLOWED_HOSTS, SITE_URL (with the port), PORT
docker compose up -d --build
docker exec school-inventory python manage.py createsuperuser
```

On every start the container applies any database changes (migrations). The standard departments, categories and rooms are created only on the first start, when the database is empty, so later edits by admins are never reset. Data (database, uploads, backups) lives in the `inventory-data` volume. Useful commands:

```bash
docker compose logs -f                                              # logs
docker exec school-inventory python manage.py backup_db             # backup into the volume (/data/backups)
docker cp school-inventory:/data/backups ./backups                  # copy backups off the container
git pull && docker compose up -d --build                            # update
```

### Windows server instead

1. Install uv, then run `uv sync --no-dev`.
2. Create the settings as environment variables (see `.env.example`), including `DATA_DIR` and `STATIC_ROOT`.
3. Run `uv run python manage.py migrate`, then `collectstatic`, then `seed_school`.
4. Serve with `uv run waitress-serve --listen=*:80 config.wsgi:application`.
5. Register that command as a Windows service with [NSSM](https://nssm.cc/).
6. Schedule `uv run python manage.py backup_db` daily in Task Scheduler.

### HTTPS (optional)

The app runs over plain HTTP on the school network, so passwords cross the network unencrypted. Keep it on the staff network.

To add HTTPS, put [Caddy](https://caddyserver.com/) in front and set `USE_HTTPS=1`. This also lets phones scan labels from inside the browser. Two ways to get a certificate:

- a real domain name with a DNS-challenge certificate;
- Caddy's `tls internal`, which needs its certificate installed on every device.

---

## For developers

Django 5.2 + SQLite, server-rendered templates with a little [htmx](https://htmx.org/), and [Pico CSS](https://picocss.com/) with a dark navy theme on top (`static/css/app.css`, colours as tokens on `:root`). There is no JavaScript build and no CDN: everything, including the [Inter](https://rsms.me/inter/) font and [Lucide](https://lucide.dev) icons (`core/icons.py`, `{% icon "name" %}`), is served locally. Dashboard charts are SVG drawn on the server (`reports/charts.py`).

| App | Contents |
|---|---|
| `accounts` | User, Department, Membership (role per department), and `scoping.py`, the one place that decides what a user can see |
| `inventory` | Location, Category, Item (kind = asset / stock / license), StockLot, StockMovement, MaintenanceRecord, Attachment; label presets; the item timeline |
| `circulation` | Person (borrowers), Checkout (loans) |
| `stocktake` | StockTake, StockTakeLine |
| `reports` | `queries.py`, pure functions of `(user, today)` |
| `core` | Dashboard, scan box, `/t/<tag>` QR target, spreadsheet import/export (`dataio/`), `seed_school` and `backup_db` |

Rules that keep the data trustworthy:

1. **Scoping.**
   - Every query for department data goes through `Model.objects.for_user(user, min_role)`.
   - Views fetch single objects with `accounts.scoping.get_scoped_object`, which returns 404 for other departments and 403 when the role is too low.
   - `tests/test_scoping.py` fails if a new URL with an object id isn't in its checklist.
2. **State changes only in services.**
   - Item status, stock quantities and loans change only through `inventory/services.py`, `circulation/services.py` and `stocktake/services.py`.
   - These run in a transaction, check the rules, record a `StockMovement` or history entry, and raise an `InventoryError` with a message the user can read.
   - SQLite runs with `transaction_mode="IMMEDIATE"`, so these checks are safe with several gunicorn workers.
3. **History.** `django-simple-history` records every change with the user who made it. Use `.save()`, not `queryset.update()`, when a change should appear in the item's history.
