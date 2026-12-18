"""多连接回归测试，在 PostgreSQL 上控制两条写入或读取路径的相对时序。"""

from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Event
from time import monotonic, sleep
from typing import Any

from django.db import DatabaseError, connection, connections


def separate_connection(fn: Callable[[], Any]) -> Any:
    """每个调用都在线程自己的连接执行，也在该线程关闭连接。"""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SET lock_timeout = '6s'")
            cursor.execute("SET statement_timeout = '15s'")
        return fn()
    except DatabaseError as exc:
        code = getattr(exc.__cause__, "sqlstate", None)
        if code == "40P01":
            raise AssertionError(f"PostgreSQL 40P01 检测到死锁，{exc}") from exc
        raise
    finally:
        connections.close_all()


class Gate:
    """只改变两个请求的先后顺序，保留被检查代码自身的事务范围。"""

    def __init__(self) -> None:
        """为两个执行阶段分别创建独立信号。"""
        self.reached = Event()
        self.release = Event()

    def stop(self) -> None:
        """第一条路径在指定位置等待第二条路径。"""
        self.reached.set()
        if not self.release.wait(12):
            raise AssertionError("未收到继续执行信号")

    def sql(self, marker: str, *, after: bool = True) -> Any:
        """在第一条匹配的 SQL 执行前或执行后暂停。"""

        def observe(execute: Any, query: str, *args: Any) -> Any:
            if marker not in query or self.reached.is_set():
                return execute(query, *args)
            if not after:
                self.stop()
                return execute(query, *args)
            result = execute(query, *args)
            self.stop()
            return result

        return connection.execute_wrapper(observe)

    def wait_for_peer(self, peer: Future[Any]) -> None:
        """第二条路径要么成功结束，要么正在等待先到的事务提交。"""
        deadline = monotonic() + 6
        while monotonic() < deadline:
            if peer.done():
                return
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT 1 FROM pg_stat_activity WHERE datname=current_database() "
                    "AND pid<>pg_backend_pid() AND cardinality(pg_blocking_pids(pid))>0"
                )
                if cursor.fetchone():
                    return
            sleep(0.01)
        raise AssertionError("未观察到预期的锁等待或提交")

    def race(self, first: Callable[[], Any], second: Callable[[], Any]) -> tuple[Any, Any]:
        """在不同连接交错两个操作，确保异常退出也能释放暂停点。"""
        with ThreadPoolExecutor(max_workers=2) as pool:
            a = pool.submit(separate_connection, first)
            try:
                if not self.reached.wait(5):
                    if a.done():
                        a.result()
                    raise AssertionError("未命中暂停位置，请核对查询或表单流程的变化")
                b = pool.submit(separate_connection, second)
                self.wait_for_peer(b)
            finally:
                self.release.set()
            return a.result(15), b.result(15)
