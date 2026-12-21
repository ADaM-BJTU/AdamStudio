#!/bin/sh
set -eu

# Configure only this task container. Retain release names and repository options.
if [ ! -d /etc/apt ]; then
  echo "APT source setup: this image uses another package manager"
  exit 0
fi
debian="${TB21_APT_MIRROR:-https://mirrors.tuna.tsinghua.edu.cn/debian}"
security="${TB21_APT_SECURITY_MIRROR:-https://mirrors.tuna.tsinghua.edu.cn/debian-security}"
ubuntu="${TB21_UBUNTU_MIRROR:-https://mirrors.tuna.tsinghua.edu.cn/ubuntu}"

# Both traditional .list files and deb822 .sources files contain repository URIs.
for file in /etc/apt/sources.list /etc/apt/sources.list.d/*.list /etc/apt/sources.list.d/*.sources; do
  [ -f "$file" ] || continue
  sed -i \
    -e "s|https\{0,1\}://security.debian.org/debian-security|$security|g" \
    -e "s|https\{0,1\}://deb.debian.org/debian-security|$security|g" \
    -e "s|https\{0,1\}://deb.debian.org/debian|$debian|g" \
    -e "s|https\{0,1\}://security.debian.org/ |$security/ |g" \
    -e "s|https\{0,1\}://archive.ubuntu.com/ubuntu|$ubuntu|g" \
    -e "s|https\{0,1\}://security.ubuntu.com/ubuntu|$ubuntu|g" \
    -e "s|https\{0,1\}://[a-z][a-z].archive.ubuntu.com/ubuntu|$ubuntu|g" \
    "$file"
  echo "APT sources ready: $file"
done

# APT supports domain-specific DIRECT routing even when the image sets a proxy.
mkdir -p /etc/apt/apt.conf.d
cat > /etc/apt/apt.conf.d/99tb21-tuna <<'EOF'
Acquire::http::Proxy::mirrors.tuna.tsinghua.edu.cn "DIRECT";
Acquire::https::Proxy::mirrors.tuna.tsinghua.edu.cn "DIRECT";
EOF

# Seed task containers from the server's verified CA bundle before HTTPS setup.
if [ -s /opt/tb21-cache/ca-certificates.crt ]; then
  mkdir -p /etc/ssl/certs
  cp /opt/tb21-cache/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt
fi

# Minimal Ubuntu images need CA certificates before using HTTPS repositories.
# APT continues to verify signed repository metadata during this HTTP bootstrap.
. /etc/os-release
# Debian Bullseye already has CA roots and will use its signed snapshot below.
if [ ! -s /etc/ssl/certs/ca-certificates.crt ]; then
  for file in /etc/apt/sources.list /etc/apt/sources.list.d/*.list /etc/apt/sources.list.d/*.sources; do
    [ -f "$file" ] || continue
    sed -i 's|https://mirrors.tuna.tsinghua.edu.cn/|http://mirrors.tuna.tsinghua.edu.cn/|g' "$file"
  done
  apt-get -o Acquire::Retries=3 -o APT::Update::Error-Mode=any update
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends ca-certificates
  for file in /etc/apt/sources.list /etc/apt/sources.list.d/*.list /etc/apt/sources.list.d/*.sources; do
    [ -f "$file" ] || continue
    sed -i 's|http://mirrors.tuna.tsinghua.edu.cn/|https://mirrors.tuna.tsinghua.edu.cn/|g' "$file"
  done
  echo "CA bootstrap ready; TUNA repositories restored to HTTPS"
fi

# Bullseye security indexes currently reference unavailable package files.
# Use the task image's original snapshot date, retaining Debian signatures.
if [ "${ID:-}" = debian ] && [ "${VERSION_CODENAME:-}" = bullseye ]; then
  snapshot="${TB21_BULLSEYE_SNAPSHOT:-20251020T000000Z}"
  snapshot_base="${TB21_BULLSEYE_SNAPSHOT_BASE:-https://snapshot.debian.org}"
  for file in /etc/apt/sources.list /etc/apt/sources.list.d/*.list /etc/apt/sources.list.d/*.sources; do
    [ -f "$file" ] || continue
    sed -i \
      -e "s|$security|$snapshot_base/archive/debian-security/$snapshot|g" \
      -e "s|$debian|$snapshot_base/archive/debian/$snapshot|g" "$file"
    case "$file" in
      *.list)
        sed -i \
          -e '/^[[:space:]]*deb.*snapshot.*debian.org/ {/check-valid-until=no/! s/^deb \[/deb [check-valid-until=no /;}' \
          -e '/^[[:space:]]*deb.*snapshot.*debian.org/s/^deb https/deb [check-valid-until=no] https/' "$file"
        ;;
      *.sources)
        # deb822 stanzas in Debian base images are separated by blank lines.
        if ! grep -q '^Check-Valid-Until:' "$file"; then
          sed -i '/^URIs:.*snapshot.*debian.org/a Check-Valid-Until: no' "$file"
        fi
        ;;
    esac
  done
  # Keep signed indexes and downloaded debs across this benchmark's QEMU reruns.
  apt_cache="/opt/tb21-cache/apt/bullseye-$snapshot"
  mkdir -p "$apt_cache/lists/partial" "$apt_cache/archives/partial"
  cat > /etc/apt/apt.conf.d/99tb21-snapshot-cache <<EOF
Dir::State::lists "$apt_cache/lists";
Dir::Cache::archives "$apt_cache/archives";
Binary::apt-get::APT::Keep-Downloaded-Packages "true";
Acquire::Languages "none";
Acquire::Retries "2";
Acquire::http::Timeout "60";
Acquire::https::Timeout "60";
EOF
  echo "Bullseye repositories fixed to snapshot $snapshot"
fi
