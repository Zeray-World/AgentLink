import asyncio
import sys

if sys.version_info >= (3, 11):
    from asyncio import timeout as deadline
else:
    from async_timeout import timeout as deadline

__all__ = ["deadline", "background"]


async def background(fn, *args):
    return await asyncio.get_running_loop().run_in_executor(None, fn, *args)
