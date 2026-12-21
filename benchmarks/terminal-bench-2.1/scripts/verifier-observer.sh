# BASH_ENV hook used only by this Terminal-Bench run to record dependency commands.
if [ "$TB21_STAGE" = "verifier" ]; then
  if [ -z "$TB21_SETUP_LOG" ]; then
    TB21_SETUP_LOG=/logs/verifier/tb21-setup-events.tsv
  fi
  mkdir -p "$(dirname "$TB21_SETUP_LOG")"
  export TB21_SETUP_LOG

  tb21_record_command() {
    local tool="$1" rc
    shift
    if command "$tool" "$@"; then
      rc=0
    else
      rc=$?
    fi
    {
      printf '%s\t%s\t' "$(date -u +%FT%TZ)" "$tool"
      printf '%q ' "$@"
      printf '\t%d\n' "$rc"
    } >> "$TB21_SETUP_LOG"
    return "$rc"
  }

  apt-get() {
    local rc
    if [ "$1" = "update" ]; then
      tb21_record_command apt-get -o DPkg::Lock::Timeout=120 \
        -o Acquire::Retries=3 -o Acquire::http::No-Cache=true \
        -o Acquire::https::No-Cache=true -o APT::Update::Error-Mode=any "$@"
      return $?
    fi
    if tb21_record_command apt-get -o DPkg::Lock::Timeout=120 "$@"; then
      return 0
    else
      rc=$?
    fi
    case " $* " in
      *" install "*)
        # Repository indexes can point at rotated security-package URLs.
        if tb21_record_command apt-get -o Acquire::Retries=3 \
          -o Acquire::http::No-Cache=true -o Acquire::https::No-Cache=true \
          -o APT::Update::Error-Mode=any update; then
          tb21_record_command apt-get -o DPkg::Lock::Timeout=120 -o Acquire::Retries=3 "$@"
          return $?
        fi
        ;;
    esac
    return "$rc"
  }
  apt() { tb21_record_command apt "$@"; }
  curl() { tb21_record_command curl "$@"; }
  wget() { tb21_record_command wget "$@"; }
  pip() { tb21_record_command pip "$@"; }
  pip3() { tb21_record_command pip3 "$@"; }
  pip3.12() { tb21_record_command pip3.12 "$@"; }
  uv() { tb21_record_command uv "$@"; }
  uvx() { tb21_record_command uvx "$@"; }
  git() { tb21_record_command git "$@"; }
  Rscript() { tb21_record_command Rscript "$@"; }
  npm() { tb21_record_command npm "$@"; }
fi
