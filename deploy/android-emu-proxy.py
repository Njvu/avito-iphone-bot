import asyncio
import base64
import os
import socket

LISTEN_HOST = "127.0.0.1"
LISTEN_PORT = int(os.environ.get("EMU_PROXY_PORT", "18080"))
TRANSPARENT_PORT = int(os.environ.get("EMU_TPROXY_PORT", "18081"))
SO_ORIGINAL_DST = 80
HEAD_LIMIT = 65536
DROP = (b"proxy-authorization:", b"proxy-connection:")


def upstream(raw: str) -> tuple[str, int, bytes]:
    raw = raw.strip().split("://", 1)[-1].rstrip("/")
    if "@" in raw:
        creds, hostport = raw.rsplit("@", 1)
        host, port = hostport.rsplit(":", 1)
    else:
        host, port, user, password = raw.split(":", 3)
        creds = f"{user}:{password}"
    return host, int(port), b"Basic " + base64.b64encode(creds.encode())


HOST, PORT, AUTH = upstream(os.environ["EMU_UPSTREAM"])


async def pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, eof: bool) -> None:
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
        if eof and writer.can_write_eof():
            writer.write_eof()
    except (ConnectionError, OSError):
        pass


async def splice(client_r, client_w, up_r, up_w) -> None:
    try:
        await asyncio.gather(pipe(client_r, up_w, False), pipe(up_r, client_w, True))
    finally:
        client_w.close()
        up_w.close()


def target(request_line: bytes) -> bytes:
    method, uri = request_line.split(b" ", 2)[:2]
    if method.upper() == b"CONNECT":
        return uri
    hostport = uri.split(b"://", 1)[-1].split(b"/", 1)[0]
    return hostport if b":" in hostport else hostport + b":80"


async def tunnel(hostport: bytes) -> tuple[asyncio.StreamReader, asyncio.StreamWriter, bytes]:
    reader, writer = await asyncio.wait_for(asyncio.open_connection(HOST, PORT), 20)
    writer.write(b"CONNECT " + hostport + b" HTTP/1.1\r\nHost: " + hostport + b"\r\nProxy-Authorization: " + AUTH + b"\r\n\r\n")
    await writer.drain()
    answer = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 30)
    return reader, writer, answer


async def handle(client_r: asyncio.StreamReader, client_w: asyncio.StreamWriter) -> None:
    try:
        head = await asyncio.wait_for(client_r.readuntil(b"\r\n\r\n"), 30)
        lines = head.split(b"\r\n")
        hostport = target(lines[0])
        up_r, up_w, answer = await tunnel(hostport)
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError, OSError, ValueError):
        if not client_w.is_closing():
            client_w.write(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
        client_w.close()
        return
    if not answer.split(b" ", 2)[1:2] == [b"200"]:
        client_w.write(answer)
        client_w.close()
        up_w.close()
        return
    if lines[0].split(b" ", 1)[0].upper() == b"CONNECT":
        client_w.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
    else:
        kept = [line for line in lines if not line.lower().startswith(DROP)]
        up_w.write(b"\r\n".join(kept))
    await splice(client_r, client_w, up_r, up_w)


def original(sock) -> bytes:
    raw = sock.getsockopt(socket.SOL_IP, SO_ORIGINAL_DST, 16)
    return f"{socket.inet_ntoa(raw[4:8])}:{int.from_bytes(raw[2:4], 'big')}".encode()


async def handle_transparent(client_r: asyncio.StreamReader, client_w: asyncio.StreamWriter) -> None:
    try:
        up_r, up_w, answer = await tunnel(original(client_w.get_extra_info("socket")))
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError, OSError, ValueError):
        client_w.close()
        return
    if not answer.split(b" ", 2)[1:2] == [b"200"]:
        client_w.close()
        up_w.close()
        return
    await splice(client_r, client_w, up_r, up_w)


async def main() -> None:
    explicit = await asyncio.start_server(handle, LISTEN_HOST, LISTEN_PORT, limit=HEAD_LIMIT)
    transparent = await asyncio.start_server(handle_transparent, LISTEN_HOST, TRANSPARENT_PORT, limit=HEAD_LIMIT)
    async with explicit, transparent:
        await asyncio.gather(explicit.serve_forever(), transparent.serve_forever())


if __name__ == "__main__":
    asyncio.run(main())
