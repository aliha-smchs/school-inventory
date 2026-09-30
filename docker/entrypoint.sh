#!/bin/sh
# Prepare the database on every start, then run the server.
# migrate applies any new database changes; seed_school only fills an empty database,
# so departments, categories and rooms edited by admins are never reset.
set -e
python manage.py migrate --noinput
python manage.py seed_school --if-empty -v0
exec "$@"
