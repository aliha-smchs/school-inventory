#!/bin/sh
# Prepare the database on every start (both commands are safe to repeat), then run the server.
set -e
python manage.py migrate --noinput
python manage.py seed_school -v0
exec "$@"
