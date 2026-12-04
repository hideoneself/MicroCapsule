"""Single process, two browser origins. Both listeners stop together."""
import asyncio
from contextlib import nullcontext
from app.config import settings


async def serve():
    import uvicorn
    from app.main import app
    from app.gateway import gateway

    class GatewayServer(uvicorn.Server):
        def capture_signals(self):
            return nullcontext()

    platform_config = uvicorn.Config(app, host=settings.host, port=settings.port, workers=1,
                                     access_log=False)
    gateway_config = uvicorn.Config(gateway, host=settings.host, port=settings.app_gateway_port,
                                    workers=1, lifespan='off', access_log=False)
    # Prebind both sockets: a conflicting gateway port must fail startup, never
    # leave a partially upgraded platform silently running.
    platform_socket = platform_config.bind_socket()
    try:
        gateway_socket = gateway_config.bind_socket()
    except BaseException:
        platform_socket.close()
        raise
    platform_server = uvicorn.Server(platform_config)
    gateway_server = GatewayServer(gateway_config)
    tasks = []
    try:
        tasks = [asyncio.create_task(platform_server.serve(sockets=[platform_socket]))]
        while not platform_server.started:
            if tasks[0].done():
                await tasks[0]
                raise RuntimeError('Platform failed to start')
            await asyncio.sleep(.05)
        tasks.append(asyncio.create_task(gateway_server.serve(sockets=[gateway_socket])))
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            await task
    finally:
        platform_server.should_exit = gateway_server.should_exit = True
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        platform_socket.close()
        gateway_socket.close()


if __name__ == '__main__':
    from app.services.sandbox_check import check_sandbox
    check_sandbox()
    asyncio.run(serve())
