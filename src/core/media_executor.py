"""Bounded daemon Futures for media preparation; importing starts no threads.

Unlike ThreadPoolExecutor, active urllib work cannot hold up interpreter exit.
There is no concurrent.futures thread registry/private atexit manipulation.
Call shutdown(wait=False, cancel_futures=True) to abandon queued work promptly;
running jobs still own their coordinator leases until they actually return.
"""
from concurrent.futures import Future
import queue
import threading


class DaemonFutureExecutor:
    def __init__(self, max_workers=4, max_queue=128, thread_name_prefix="pix-media-prepare"):
        self._max_workers = max(1, int(max_workers))
        self._queue = queue.Queue(maxsize=max(1, int(max_queue)))
        self._prefix = thread_name_prefix
        self._lock = threading.Lock()
        self._threads = []
        self._closed = False

    def submit(self, fn, /, *args, **kwargs):
        future = Future()
        with self._lock:
            if self._closed:
                raise RuntimeError("media_executor_shutdown")
            try:
                self._queue.put_nowait((future, fn, args, kwargs))
            except queue.Full:
                raise RuntimeError("media_queue_full") from None
            if len(self._threads) < self._max_workers:
                thread = threading.Thread(target=self._run, daemon=True,
                                          name=f"{self._prefix}-{len(self._threads)}")
                try:
                    thread.start()
                except BaseException:
                    future.cancel()
                    raise
                self._threads.append(thread)
        return future

    def _run(self):
        while True:
            try:
                job = self._queue.get(timeout=.05)
            except queue.Empty:
                with self._lock:
                    if self._closed:
                        return
                continue
            future, fn, args, kwargs = job
            try:
                if future.set_running_or_notify_cancel():
                    try:
                        result = fn(*args, **kwargs)
                    except BaseException as exc:
                        future.set_exception(exc)
                    else:
                        future.set_result(result)
            finally:
                self._queue.task_done()
                # Do not retain the last job (or its sensitive attachments).
                del job, future, fn, args, kwargs
                if "result" in locals():
                    del result

    def shutdown(self, wait=True, *, cancel_futures=False):
        cancelled = []
        with self._lock:
            self._closed = True
            if cancel_futures:
                while True:
                    try:
                        future, _, _, _ = self._queue.get_nowait()
                    except queue.Empty:
                        break
                    cancelled.append(future)
                    self._queue.task_done()
            threads = list(self._threads)
        # Future callbacks may submit/shut down; never invoke them under our lock.
        for future in cancelled:
            future.cancel()
        if wait:
            for thread in threads:
                if thread is not threading.current_thread():
                    thread.join()
