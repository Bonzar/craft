#!/bin/sh
set -eu
export PGPASSWORD
PGPASSWORD=$(cat /stage/ready/postgres-password)
# Validate the restored control-plane metadata without any writes or printing
# resource configuration. Runtime health and Docker target still need verification.
if ! result=$(psql -X -qAt -v ON_ERROR_STOP=1 -h postgres -U coolify -d coolify <<'SQL'
BEGIN READ ONLY;
SELECT CASE WHEN
    (SELECT count(*) FROM projects) = 1
    AND (SELECT count(*) FROM applications WHERE deleted_at IS NULL) = 0
    AND (SELECT count(*) FROM services WHERE deleted_at IS NULL) = 1
    AND EXISTS (
      SELECT 1
      FROM services s JOIN environments e ON e.id = s.environment_id
      JOIN projects p ON p.id = e.project_id
      WHERE s.deleted_at IS NULL AND p.name = 'craft-base-visual-test'
        AND lower(e.name) = 'test' AND s.name = 'craft-base-visual-test'
        AND NOT EXISTS (
          SELECT 1 FROM environments elsewhere
          WHERE elsewhere.project_id = p.id AND elsewhere.id != e.id
            AND EXISTS (SELECT 1 FROM services x WHERE x.environment_id = elsewhere.id AND x.deleted_at IS NULL)
        )
    ) THEN 'ready' ELSE 'hold' END;
ROLLBACK;
SQL
); then
    echo 'Coolify TEST archive schema check failed' >&2
    exit 1
fi
if [ "$result" != ready ]; then
    echo 'Coolify archive does not contain the expected isolated TEST Service' >&2
    exit 1
fi
echo 'Coolify archive contains the isolated Base/Visual TEST Service'
