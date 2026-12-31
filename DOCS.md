# AiRTSP2Ice 1.0.0

## Architecture
One Icecast server on `icecast_port` (default 8000), AirPlay music on `mount` (default musik.mp3), original Air2Ice artwork proxy on `art_port` (default 8001), and RTSP metadata proxy on `rtsp_art_port` (default 8002). RTSP sources are published directly to localhost Icecast using its generated source password. No second Icecast or Air2Ice installation is required.

## Example RTSP relay
```yaml
rtsp_relays:
  - name: Birdseye
    enabled: true
    input_url: rtsp://local-frigate-rk:8554/birdseye
    input_query: audio=aac
    mount: /birdseye.mp3
    sensor_entity: binary_sensor.birdseye_motion
    cover_url: "http://local-frigate-rk:1984/api/frame.jpeg?src=birdseye"
    cover_interval: 10
```

Listen on `http://HA-IP:8002/birdseye.mp3` for ICY StreamTitle and StreamUrl, and `http://HA-IP:8002/birdseye.jpg` for the JPEG. The direct Icecast mount is `http://HA-IP:8000/birdseye.mp3`. The original music artwork stream remains `http://HA-IP:8001/musik.mp3`.

`homeassistant_api: true` permits the Supervisor-token sensor and camera APIs. Direct `cover_url` takes priority over `cover_camera` and does not send the token to go2rtc. The current cover is resized to 320x320 and <=48KB, with UUID cache busting on changes. Sensor title contains state and `last_changed` in local time. RTSP metadata proxy is intended for MP3 streams.

## Sensor entity

The sensor entity is optional. Without it, ICY `StreamTitle` uses `server_description` (falling back to the station name); the HTTP response also carries `icy-name` and `icy-description`. Cover polling is independent of sensor configuration.

## Configurable JPEG output

Per RTSP relay, configure:

```yaml
cover_resolution: 640  # square output: 640 x 640; default 320, range 128-1280
cover_quality: 85      # requested JPEG quality; default 75, range 20-95
cover_max_kb: 150      # file size limit; default 48 KB, range 16-1024
```

The complete camera image is stretched to the requested square size, without cropping. JPEG encoding starts at `cover_quality`; when the file exceeds `cover_max_kb`, quality is reduced until it fits. If it cannot fit, the previous valid cover is kept. Existing relay configurations retain 320 x 320, quality 75 and 48 KB. Audio, sensor titles, ICY metadata, s6 and Home Assistant API permissions are unchanged.
