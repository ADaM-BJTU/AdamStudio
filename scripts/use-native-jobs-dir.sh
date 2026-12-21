# Add the benchmark's default output only when the caller supplies no job configuration or directory.
set_native_jobs_dir() {
  local directory="$1" option
  shift
  native_jobs_args=()
  for option in "$@"; do
    case "$option" in
      -c|-c?*|--config|--config=*|-o|-o?*|--jobs-dir|--jobs-dir=*) return 0 ;;
    esac
  done
  native_jobs_args=(--jobs-dir "$directory")
}

