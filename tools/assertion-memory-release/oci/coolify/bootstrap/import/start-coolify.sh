#!/bin/sh
set -eu
set -a
. /stage/ready/runtime/settings
set +a
export APP_NAME=Coolify APP_ENV=production DB_HOST=postgres DB_USERNAME=coolify DB_DATABASE=coolify REDIS_HOST=redis SCHEDULER_ENABLED=false
exec docker-php-serversideup-entrypoint /init
