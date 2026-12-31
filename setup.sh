#!/command/with-contenv bashio
# One-time configuration for the s6-rc services.
set -euo pipefail

RUN_DIR="/run/aic"
APP_DIR="/app"

rand() { head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n'; }

AIRPLAY_NAME="$(bashio::config airplay_name 'Radio (Icecast)')"
ICE_PORT="$(bashio::config icecast_port 8000)"
MOUNT_NAME="$(bashio::config mount 'musik.mp3')"
BITRATE="$(bashio::config bitrate 128)"
IGNORE_VOLUME="$(bashio::config ignore_volume true)"
OWN_MDNS="$(bashio::config own_mdns false)"
MOUNT="/${MOUNT_NAME#/}"
ART_PORT="$(bashio::config art_port 8001)"
[[ "$ART_PORT" =~ ^[0-9]+$ ]] && (( ART_PORT > 0 && ART_PORT <= 65535 && ART_PORT != ICE_PORT )) || bashio::exit.nok "Invalid artwork port"

# Credentials: empty passwords are generated randomly at every startup
# (preventing external source logins and administrative access).
ADMIN_USER="$(bashio::config icecast_admin_user '')"
ADMIN_PW="$(bashio::config icecast_admin_password '')"
SOURCE_PW="$(bashio::config icecast_source_password '')"
[ -n "$ADMIN_USER" ] || ADMIN_USER="admin"

# HA schema validates options; repeat critical checks for generated config safety.
[[ "$ICE_PORT" =~ ^[0-9]+$ ]] && (( ICE_PORT >= 1 && ICE_PORT <= 65535 )) || bashio::exit.nok 'Invalid Icecast port'
[[ "$BITRATE" =~ ^(96|128|192|256)$ ]] || bashio::exit.nok 'Invalid MP3 bitrate'
[[ "$MOUNT_NAME" =~ ^[A-Za-z0-9._-]+$ ]] || bashio::exit.nok 'Invalid mountpoint'
[[ "$ADMIN_USER" =~ ^[A-Za-z0-9._-]+$ ]] || bashio::exit.nok 'Invalid admin username'
# No quotes, backslashes, or line breaks in values interpolated into Liquidsoap/shairport configs.
if [[ "$AIRPLAY_NAME" == *'"'* || "$AIRPLAY_NAME" == *'\'* || "$AIRPLAY_NAME" == *$'\n'* || "$AIRPLAY_NAME" == *$'\r'* ]]; then
  bashio::exit.nok 'AirPlay name contains unsupported characters'
fi

CUSTOM_ADMIN=yes; [ -n "$ADMIN_PW" ] || { CUSTOM_ADMIN=no; ADMIN_PW="$(rand)"; }
CUSTOM_SOURCE=yes; [ -n "$SOURCE_PW" ] || { CUSTOM_SOURCE=no; SOURCE_PW="$(rand)"; }
# Internal RTSP source always uses the same Icecast source password.
# No extra user-provided password is needed.


# Escape values for XML (&, <, >, quotation marks)
xml() { printf '%s' "$1" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g' -e 's/"/\&quot;/g' -e "s/'/\&apos;/g"; }
X_ADMIN_USER="$(xml "$ADMIN_USER")"
X_ADMIN_PW="$(xml "$ADMIN_PW")"
X_SOURCE_PW="$(xml "$SOURCE_PW")"

RTSP_ART_PORT="$(bashio::config rtsp_art_port 8002)"
[[ "$RTSP_ART_PORT" =~ ^[0-9]+$ ]] && (( RTSP_ART_PORT > 0 && RTSP_ART_PORT <= 65535 && RTSP_ART_PORT != ICE_PORT && RTSP_ART_PORT != ART_PORT )) || bashio::exit.nok 'Invalid RTSP artwork port'
mkdir -p "$RUN_DIR"
# Render RTSP options using Bashio (same Supervisor configuration as AirPlay).
# Bashio arrays are line-oriented, so use the validated Supervisor options JSON.
# Do not write credentials to logs.
RTSP_RAW="$(curl -fsS -H "Authorization: Bearer ${SUPERVISOR_TOKEN}" http://supervisor/addons/self/options/config)"
printf '%s' "$RTSP_RAW" | jq --arg pw "$SOURCE_PW" --argjson port "$ICE_PORT" '
  (.data // .) | (.options // .) |
  {icecast: {host:"127.0.0.1", port:$port, tls:false, username:"source", password:$pw},
   defaults:(.rtsp_defaults // {codec:"mp3",bitrate:"64k",sample_rate:48000,channels:2,rtsp_transport:"tcp",reconnect_delay:5,loglevel:"warning"}),
   relays:(.rtsp_relays // [])}' > "$RUN_DIR/rtsp-options.json"
chmod 600 "$RUN_DIR/rtsp-options.json"

PCM_PIPE="$RUN_DIR/airplay.pcm"
META_PIPE="$RUN_DIR/metadata"
rm -f "$PCM_PIPE" "$META_PIPE"
mkfifo "$PCM_PIPE"

# ---------- Icecast ----------
cat > "$RUN_DIR/icecast.xml" <<EOF
<icecast>
  <limits>
    <clients>50</clients>
    <sources>10</sources>
    <queue-size>262144</queue-size>
    <client-timeout>30</client-timeout>
    <header-timeout>15</header-timeout>
    <source-timeout>10</source-timeout>
    <burst-on-connect>1</burst-on-connect>
    <burst-size>65535</burst-size>
  </limits>
  <authentication>
    <source-password>${X_SOURCE_PW}</source-password>
    <relay-password>${X_ADMIN_PW}</relay-password>
    <admin-user>${X_ADMIN_USER}</admin-user>
    <admin-password>${X_ADMIN_PW}</admin-password>
  </authentication>
  <hostname>localhost</hostname>
  <listen-socket>
    <port>${ICE_PORT}</port>
  </listen-socket>
  <fileserve>1</fileserve>
  <paths>
    <basedir>/usr/share/icecast2</basedir>
    <logdir>${RUN_DIR}/icecast-log</logdir>
    <webroot>/usr/share/icecast2/web</webroot>
    <adminroot>/usr/share/icecast2/admin</adminroot>
    <alias source="/" destination="/status.xsl"/>
  </paths>
  <logging>
    <accesslog>access.log</accesslog>
    <errorlog>error.log</errorlog>
    <loglevel>3</loglevel>
    <logsize>2000</logsize>
  </logging>
  <security>
    <chroot>0</chroot>
    <changeowner>
      <user>icecast2</user>
      <group>icecast</group>
    </changeowner>
  </security>
</icecast>
EOF
mkdir -p "$RUN_DIR/icecast-log"
touch "$RUN_DIR/icecast-log/error.log" "$RUN_DIR/icecast-log/access.log"
chown -R icecast2:icecast "$RUN_DIR/icecast-log"
chmod 755 "$RUN_DIR"
chmod 644 "$RUN_DIR/icecast.xml"

# ---------- Liquidsoap ----------
cat > "$RUN_DIR/airplay.liq" <<EOF
# The container runs as root; Liquidsoap requires explicit permission
settings.init.allow_root := true

# PCM (44.1 kHz, 16-bit stereo) from shairport-sync; the stream stays online during silence
airplay = input.external.rawaudio(
  id="airplay",
  buffer=0.5,
  max=10.,
  restart=true,
  channels=2,
  samplerate=44100,
  "cat ${PCM_PIPE}"
)
radio = mksafe(airplay)

output.icecast(
  %mp3(bitrate=${BITRATE}),
  host="127.0.0.1",
  port=${ICE_PORT},
  # Read the password from the environment to avoid escaping problems in this file
  password=environment.get("AIC_SOURCE_PASSWORD"),
  mount="${MOUNT}",
  name="${AIRPLAY_NAME}",
  description="Music Assistant audio via AirPlay",
  public=false,
  radio
)
EOF

# ---------- shairport-sync ----------
VOLUME_LINE=""
if [ "$IGNORE_VOLUME" = "true" ]; then
  VOLUME_LINE='ignore_volume_control = "yes";'
fi
cat > "$RUN_DIR/shairport-sync.conf" <<EOF
general = {
  name = "${AIRPLAY_NAME}";
  output_backend = "pipe";
  ${VOLUME_LINE}
};
sessioncontrol = {
  allow_session_interruption = "yes";
  session_timeout = 120;
};
pipe = {
  name = "${PCM_PIPE}";
};
metadata = {
  enabled = "yes";
  include_cover_art = "yes";
  pipe_name = "${META_PIPE}";
  pipe_timeout = 5000;
};
EOF


# Export only to local, root-readable runtime environment. Never log secrets.
umask 077
{
  for key in SOURCE_PW ADMIN_USER ADMIN_PW ICE_PORT MOUNT AIRPLAY_NAME META_PIPE OWN_MDNS ART_PORT; do
    printf 'export %s=%q\n' "$key" "${!key}"
  done
} > "$RUN_DIR/runtime.env"
chmod 600 "$RUN_DIR/runtime.env"
if [ -z "${AIC_NO_SHAIRPORT:-}" ] && ! shairport-sync -V 2>&1 | grep -q -- '-pipe-'; then
  bashio::exit.nok 'shairport-sync does not support the pipe backend'
fi
bashio::log.info "Radio-URL: http://<HA-IP>:${ICE_PORT}${MOUNT}"
bashio::log.info "Admin password configured: ${CUSTOM_ADMIN}; external source password configured: ${CUSTOM_SOURCE}"
