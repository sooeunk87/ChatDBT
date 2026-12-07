set -eu

data_dir=${CHATDBT_DATA_DIR:-/data}
mkdir -p "$data_dir"
if [ "$(id -u)" = 0 ]; then
  if ! gosu chatdbt test -w "$data_dir"; then
    chown chatdbt:chatdbt "$data_dir"
  fi
  gosu chatdbt test -w "$data_dir"
  exec gosu chatdbt uvicorn backend.main:app --host 0.0.0.0 --port "${PORT:-8000}" --workers 1
fi

test -w "$data_dir"
exec uvicorn backend.main:app --host 0.0.0.0 --port "${PORT:-8000}" --workers 1
