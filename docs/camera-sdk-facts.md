# QY / HVX cameras: how they behave

What Zirp's camera code relies on when it talks to these cameras through the
vendor's SDK. The order of the calls is in the
[SDK host's README](../tools/hvx_sdk_host/README.md#sdk-sequence); setting a
camera up is in [cameras.md](cameras.md).

## Connection

- The control connection is TCP, port 30000. Port 0 means 30000 to the SDK, and
  a timeout of 0 means 3 seconds.
- The SDK holds at most 32 cameras in one process.
- The SDK reconnects by itself after the first successful connection. Picture
  callbacks must be registered **for every connection**, or the camera sends no
  pictures; Zirp registers them again when a camera comes back.
- Finding cameras is a network broadcast, so it only sees the local network.
- The SDK files belong together. Do not mix DLLs from two SDK versions.
- The SDK is 32-bit, which is why it runs in its own process.

## Pictures and plate reads

- Live video and plate reads are separate paths. Live video is an RTSP session
  the SDK opens itself; a plate read arrives with its own pictures through the
  picture callback.
- A read brings the plate, its box, score, direction, capture time, a vehicle
  number, and two pictures: the whole scene and the vehicle. Use those pictures
  for the read, never a later live frame.
- **Picture number 0 is not unique.** It can mean "live result". Never use it
  alone to recognise a read or to look up its picture.
- After a reconnect the camera can send reads it stored while offline. They
  are old: they must not open a barrier.
- A snapshot command returns before the picture exists. The picture comes
  through the callback.
- The SDK drops old video when a reader is slow, so skipped frames are normal.
- The SDK's "current JPEG" can be the same picture twice. Getting one is no
  proof that the video is moving.

## The camera's own zones

The camera can report eight points: four for the plate area, two for the stop
line and two for the line before it. Not every firmware returns all of them.

## Barrier

- Barrier states are 1 open, 2 close and 3 stop.
- Success means that the camera accepted the command. It does **not** mean that
  the boom moved; only a loop or sensor can tell.
- Sending it again can pulse the relay again, so a failed or unclear command is
  not simply repeated.

The ground-loop boards have [a page of their own](loop-boards.md).
