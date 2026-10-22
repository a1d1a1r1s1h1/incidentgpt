"""A tiny TCP forwarder, run inside a container on the kind network (see kind-api-proxy.ps1).

Windows can reserve the TCP port that kind published for its API server (an "excluded port range" that
changes on every reboot), so Docker cannot publish it and kubectl gets "connection refused" although the
cluster is healthy. This container publishes a different, free host port and relays raw TCP to the API
server. It adds no authentication and removes none: kubectl still presents the kubeconfig's client
certificate to the API server itself.
"""
import asyncio
import os

LISTEN_PORT = 58123  # inside the container; the script maps a host port onto it
UPSTREAM = (os.environ.get("UPSTREAM", "incidentgpt-control-plane"), 6443)


async def pipe(reader, writer):
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except Exception:
        pass
    finally:
        writer.close()


async def handle(client_reader, client_writer):
    try:
        up_reader, up_writer = await asyncio.open_connection(*UPSTREAM)
    except Exception:
        client_writer.close()
        return
    await asyncio.gather(pipe(client_reader, up_writer), pipe(up_reader, client_writer))


async def main():
    server = await asyncio.start_server(handle, "0.0.0.0", LISTEN_PORT)
    async with server:
        await server.serve_forever()


asyncio.run(main())
