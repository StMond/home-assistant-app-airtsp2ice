#!/command/with-contenv bashio
set -Eeuo pipefail
pids=()
stopping=0
timeout_option=""
log() { local level="$1"; shift; "bashio::log.${level}" "$*"; }
config() { local v; v="$(jq -r --arg key "$1" 'getpath(($key | gsub("\\["; ".") | gsub("\\]"; "") | split(".") | map(if test("^[0-9]+$") then tonumber else . end))) // empty' /run/aic/rtsp-options.json)"; printf '%s' "$v"; }
stop_all() {
    ((stopping)) && return 0
    stopping=1
    log info "Stopping RTSP relays"
    local pid
    for pid in "${pids[@]}"; do kill -TERM "$pid" 2>/dev/null || true; done
    wait || true
}
trap stop_all TERM INT
url_encode() { jq -nr --arg v "$1" '$v|@uri'; }
relay_val() {
    local idx="$1" key="$2" v
    v="$(config "relays[${idx}].${key}")"
    if [[ -z "$v" ]]; then v="$(config "defaults.${key}")"; fi
    printf '%s' "$v"
}
validate_header() {
    [[ "$1" != *$'\r'* && "$1" != *$'\n'* ]]
}
detect_timeout() {
    local options
    options="$(ffmpeg -hide_banner -h demuxer=rtsp 2>&1 || true)"
    if grep -Eq '^[[:space:]]+-timeout[[:space:]]' <<<"$options"; then timeout_option=-timeout
    elif grep -Eq '^[[:space:]]+-stimeout[[:space:]]' <<<"$options"; then timeout_option=-stimeout
    else log warning "No RTSP socket timeout option found"; return 0; fi
    log info "RTSP timeout: ${timeout_option} 15s"
}
run_relay() {
    local idx="$1" name input_url input_user input_pass input_query mount codec bitrate rate channels transport
    local server_name server_description reconnect loglevel encoder muxer mime scheme host port ice_user ice_pass
    local bitrate_kbps headers output_url input_host credentials sep rc=0 ffmpeg_pid="" delay_pid=""
    local -a input_opts meta_opts
    name="$(config "relays[${idx}].name")"
    input_url="$(config "relays[${idx}].input_url")"
    input_user="$(config "relays[${idx}].input_username")"
    input_pass="$(config "relays[${idx}].input_password")"
    input_query="$(config "relays[${idx}].input_query")"
    mount="$(config "relays[${idx}].mount")"
    codec="$(relay_val "$idx" codec)"
    bitrate="$(relay_val "$idx" bitrate)"
    rate="$(relay_val "$idx" sample_rate)"
    channels="$(relay_val "$idx" channels)"
    transport="$(relay_val "$idx" rtsp_transport)"
    server_name="$(config "relays[${idx}].server_name")"
    server_description="$(config "relays[${idx}].server_description")"
    reconnect="$(config defaults.reconnect_delay)"
    loglevel="$(config defaults.loglevel)"
    host="$(config icecast.host)"; port="$(config icecast.port)"
    ice_user="$(config icecast.username)"; ice_pass="$(config icecast.password)"
    if [[ "$(config icecast.tls)" == true ]]; then scheme=https; else scheme=http; fi
    [[ -n "$name" ]] || name="Relay $idx"
    [[ "$mount" == /* ]] || mount="/$mount"
    case "$codec" in
      mp3) encoder=libmp3lame; muxer=mp3; mime=audio/mpeg;;
      aac) encoder=aac; muxer=adts; mime=audio/aac;;
      opus) encoder=libopus; muxer=ogg; mime=audio/ogg;;
      *) log error "[$name] Invalid codec"; return 1;;
    esac
    [[ "$bitrate" =~ ^[0-9]+[kK]$ ]] || { log error "[$name] bitrate must be e.g. 64k"; return 1; }
    bitrate_kbps="${bitrate%[kK]}"
    [[ "$rate" =~ ^[0-9]+$ && "$channels" =~ ^[12]$ && "$reconnect" =~ ^[0-9]+$ ]] || { log error "[$name] Invalid sample_rate/channels/reconnect_delay"; return 1; }
    [[ "$input_url" == rtsp://* || "$input_url" == rtsps://* ]] || { log error "[$name] Invalid RTSP URL"; return 1; }
    [[ "$transport" =~ ^(tcp|udp|http|udp_multicast)$ ]] || { log error "[$name] Invalid RTSP transport"; return 1; }
    validate_header "$server_name" && validate_header "$server_description" || { log error "[$name] Newlines in metadata are not allowed"; return 1; }
    if [[ -n "$input_user" ]]; then
      local proto="${input_url%%://*}://" rest="${input_url#*://}"
      [[ "${rest%%/*}" != *@* ]] || { log error "[$name] URL already has credentials"; return 1; }
      credentials="$(url_encode "$input_user")"
      [[ -z "$input_pass" ]] || credentials+=":$(url_encode "$input_pass")"
      input_url="${proto}${credentials}@${rest}"
    fi
    input_query="${input_query#\?}"; input_query="${input_query#&}"
    if [[ -n "$input_query" ]]; then
      if [[ "$input_url" == *\?* ]]; then sep='&'; else sep='?'; fi
      input_url+="${sep}${input_query}"
    fi
    # HTTP PUT carries the source audio and all metadata on ONE connection.
    # Icecast does not accept Transfer-Encoding: chunked.
    headers="ice-bitrate: ${bitrate_kbps}"$'\r\n'
    headers+="ice-audio-info: samplerate=${rate};channels=${channels};bitrate=${bitrate_kbps}"$'\r\n'
    [[ -z "$server_name" ]] || headers+="ice-name: ${server_name}"$'\r\n'
    [[ -z "$server_description" ]] || headers+="ice-description: ${server_description}"$'\r\n'
    output_url="${scheme}://$(url_encode "$ice_user"):$(url_encode "$ice_pass")@${host}:${port}${mount}"
    input_opts=(-rtsp_transport "$transport")
    [[ -z "$timeout_option" ]] || input_opts+=("$timeout_option" 15000000)
    trap '[[ -z "$ffmpeg_pid" ]] || { kill -TERM "$ffmpeg_pid" 2>/dev/null || true; wait "$ffmpeg_pid" 2>/dev/null || true; }; [[ -z "$delay_pid" ]] || kill "$delay_pid" 2>/dev/null || true; exit 0' TERM INT
    while :; do
      log info "[$name] Starting ${codec}/${bitrate}, ${rate}Hz, ${channels}ch -> ${host}:${port}${mount}"
      rc=0
      ffmpeg -hide_banner -nostdin -loglevel "$loglevel" "${input_opts[@]}" -i "$input_url" \
        -map 0:a:0 -vn -sn -dn -c:a "$encoder" -b:a "$bitrate" -ar "$rate" -ac "$channels" \
        -method PUT -chunked_post 0 -send_expect_100 1 -headers "$headers" -content_type "$mime" \
        -f "$muxer" "$output_url" &
      ffmpeg_pid=$!
      wait "$ffmpeg_pid" || rc=$?
      ffmpeg_pid=""
      log warning "[$name] FFmpeg exited (${rc}); reconnecting in ${reconnect}s"
      sleep "$reconnect" & delay_pid=$!
      wait "$delay_pid" || true
      delay_pid=""
    done
}
main() {
  local count i enabled started=0
  [[ -s /run/aic/rtsp-options.json ]] || return 1
  detect_timeout
  count="$(jq -r '.relays | length' /run/aic/rtsp-options.json)"
  [[ "$count" =~ ^[0-9]+$ ]] || { log fatal "Invalid relay count"; return 1; }
  for ((i=0;i<count;i++)); do
    enabled="$(config "relays[${i}].enabled")"
    [[ "$enabled" == true ]] || continue
    run_relay "$i" & pids+=("$!")
    started=$((started+1))
  done
  ((started > 0)) || { log fatal "No enabled relays"; return 1; }
  log info "Started ${started} independent relays"
  wait
}
main
