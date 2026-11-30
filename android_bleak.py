"""Make bleak's Android Java helpers resolvable off the Python main thread.

jnius uses JNI FindClass. A Python threading.Thread is a native thread that
pyjnius attaches to the JVM, so FindClass uses the system/boot ClassLoader and
cannot see APK classes such as com.github.hbldh.bleak.PythonScanCallback.

A Java Thread that enters Python through org.jnius.NativeInvocationHandler
(loaded by the app ClassLoader) makes FindClass use the app loader, so the
same classes resolve. The GUI SCAN button and connect paths must run bleak
work this way; calling find_toys on the activity thread is not enough.

GATT callbacks are also dangerous: Android often delivers them on a looper
thread (sometimes the activity/SDL thread). An exception escaping a
Java->Python callback is a JNI abort — the screen flashes white and the
process dies, with no Python traceback. All JNI dispatch for connect /
notify / write / read is posted to a dedicated HandlerThread (has a Looper
and the app ClassLoader), and every Java->Python callback is wrapped so
exceptions cannot reach JNI.
"""
from __future__ import annotations

import queue
import threading
import time
import traceback

from compat import is_android

_BLEAK_JAVA = (
    "com.github.hbldh.bleak.PythonScanCallback",
    "com.github.hbldh.bleak.PythonScanCallback$Interface",
    "com.github.hbldh.bleak.PythonBluetoothGattCallback",
    "com.github.hbldh.bleak.PythonBluetoothGattCallback$Interface",
)

_tls = threading.local()
_init_lock = threading.Lock()
_initialized = False
_python_main = None
_app_classloader = None
_FnRunnable = None
_live = []  # prevent Java Runnable / Thread from being GC'd mid-run
_handler = None  # android.os.Handler on the BLE HandlerThread
_handler_thread = None
_java_crash_handler = None
_patched_bleak = False
_handler_pending = 0
_handler_beat = 0.0
_handler_beat_runnable = None
_ble_writes = 0
_ble_notifies = 0
_ble_sum_t = 0.0


def ble_handler_stats():
    """Queue depth and heartbeat age for the BLE HandlerThread (Debug log / keep-alive)."""
    age = (time.time() - _handler_beat) if _handler_beat else -1.0
    return {"pending": _handler_pending, "age": age, "alive": _handler is not None}


def _log_traffic(kind, detail):
    """Rate-limit routine write/notify logs so log I/O cannot stall play."""
    global _ble_writes, _ble_notifies, _ble_sum_t
    if kind == "write":
        _ble_writes += 1
    else:
        _ble_notifies += 1
    now = time.time()
    if _ble_sum_t == 0.0:
        _ble_sum_t = now
    if now - _ble_sum_t >= 2.0:
        _log("[ble] traffic: %d writes, %d notifies in %.1fs (%s)" % (
            _ble_writes, _ble_notifies, now - _ble_sum_t, detail))
        _ble_writes = 0
        _ble_notifies = 0
        _ble_sum_t = now


class _JavaThreadWrap:
    """Present a Python threading.Thread-like join(timeout_seconds) API."""

    def __init__(self, jt):
        self._jt = jt
        self.name = str(jt.getName()) if hasattr(jt, "getName") else "java-thread"
        self.daemon = True

    def join(self, timeout=None):
        if timeout is None:
            self._jt.join()
        else:
            self._jt.join(int(max(1, float(timeout) * 1000)))

    def is_alive(self):
        try:
            return bool(self._jt.isAlive())
        except Exception:
            return False


def _log(msg):
    try:
        from droid_commander import log
        log(msg)
    except Exception:
        try:
            print(msg)
        except Exception:
            pass


def _crumb(step):
    try:
        from droid_commander import breadcrumb
        breadcrumb(step)
    except Exception:
        _log("[crumb] " + str(step))


def _runnable_cls():
    global _FnRunnable
    if _FnRunnable is not None:
        return _FnRunnable
    from jnius import PythonJavaClass, java_method

    class FnRunnable(PythonJavaClass):
        # java.lang.Runnable is a framework type; the system loader can
        # resolve it even on a native-attached Python thread.
        __javainterfaces__ = ["java/lang/Runnable"]

        def __init__(self, cb):
            super().__init__()
            self._cb = cb

        @java_method("()V")
        def run(self):
            try:
                self._cb()
            except Exception:
                _log("FnRunnable: " + traceback.format_exc())

    _FnRunnable = FnRunnable
    return _FnRunnable


def init_android_bleak_jni():
    """Call once on the activity / Python main thread, before any worker scan."""
    global _initialized, _python_main, _app_classloader
    if not is_android():
        return False
    with _init_lock:
        if _initialized:
            return True
        from jnius import autoclass
        _python_main = threading.current_thread()
        activity = autoclass("org.kivy.android.PythonActivity").mActivity
        if activity is None:
            raise RuntimeError("PythonActivity.mActivity is not ready")
        loader = activity.getClassLoader()
        _app_classloader = loader
        autoclass("java.lang.Thread").currentThread().setContextClassLoader(loader)
        for name in _BLEAK_JAVA:
            cls = autoclass(name)
            _log("preload %s -> %s" % (name, cls))
        # Importing defs + client on this thread resolves PythonJavaClass
        # interfaces with the app ClassLoader before any worker does it.
        from bleak.backends.p4android import defs as _defs  # noqa: F401
        try:
            from bleak.backends.p4android import client as _client  # noqa: F401
            from bleak.backends.p4android import scanner as _scanner  # noqa: F401
            from bleak.backends.p4android import utils as _utils  # noqa: F401
        except Exception as e:
            _log("p4android client import during JNI init: %r" % e)
        _start_ble_handler_thread()
        _patch_bleak_jni()
        _install_java_crash_handler()
        _initialized = True
        _log("android bleak JNI helpers preloaded on %s" % _python_main.name)
        return True


def _set_thread_loader():
    if _app_classloader is None:
        return
    try:
        from jnius import autoclass
        autoclass("java.lang.Thread").currentThread().setContextClassLoader(_app_classloader)
    except Exception:
        pass


_jobs = queue.Queue()


def pump_android_jobs(max_n=32):
    """Run pending BLE/JNI jobs on the activity / Python main thread."""
    if not is_android():
        return 0
    if _python_main is not None and threading.current_thread() is not _python_main:
        return 0
    n = 0
    while n < max_n:
        try:
            job = _jobs.get_nowait()
        except queue.Empty:
            break
        try:
            job()
        except Exception:
            traceback.print_exc()
            _log("pump_android_jobs: " + traceback.format_exc())
        n += 1
    return n


def _on_main():
    return _python_main is not None and threading.current_thread() is _python_main


def _on_ble_handler_thread():
    if getattr(_tls, "on_ble_handler", False):
        return True
    if _handler_thread is None:
        return False
    try:
        from jnius import autoclass
        cur = autoclass("java.lang.Thread").currentThread()
        if cur.equals(_handler_thread):
            return True
        if hasattr(cur, "getId") and cur.getId() == _handler_thread.getId():
            return True
    except Exception:
        pass
    return False


def _start_ble_handler_thread():
    """Dedicated HandlerThread: has a Looper + the app ClassLoader.

    connectGatt / GATT writes must run on a thread with a Looper. Doing
    them on the activity thread would deliver callbacks onto the SDL
    thread, where an exception kills the app (white flash).
    """
    global _handler, _handler_thread
    if not is_android() or _handler is not None:
        return
    from jnius import autoclass
    HandlerThread = autoclass("android.os.HandlerThread")
    Handler = autoclass("android.os.Handler")
    ht = HandlerThread("boltcommander-ble")
    if _app_classloader is not None:
        try:
            ht.setContextClassLoader(_app_classloader)
        except Exception:
            pass
    ht.start()
    looper = ht.getLooper()
    handler = Handler(looper)
    ev = threading.Event()

    def setup():
        _tls.on_ble_handler = True
        _tls.on_app_java_thread = True
        _set_thread_loader()
        ev.set()

    runnable = _runnable_cls()(setup)
    _live.append(runnable)
    handler.post(runnable)
    if not ev.wait(10):
        _log("BLE HandlerThread setup timed out")
    _handler_thread = ht
    _handler = handler
    _live.append(ht)
    _log("BLE HandlerThread started")

    global _handler_beat, _handler_beat_runnable

    def _beat():
        global _handler_beat
        _handler_beat = time.time()
        if _handler is not None:
            try:
                _handler.postDelayed(_handler_beat_runnable, 2000)
            except Exception:
                pass

    _handler_beat_runnable = _runnable_cls()(_beat)
    _live.append(_handler_beat_runnable)
    handler.post(_handler_beat_runnable)


def run_on_ble_handler(fn, timeout=30):
    """Run fn on the BLE HandlerThread (app ClassLoader + Looper)."""
    if not is_android():
        return fn()
    init_android_bleak_jni()
    if _on_ble_handler_thread():
        _set_thread_loader()
        return fn()
    if _handler is None:
        return run_with_app_classloader(fn)

    box = {}
    ev = threading.Event()

    def body():
        global _handler_pending
        _tls.on_ble_handler = True
        _tls.on_app_java_thread = True
        _set_thread_loader()
        try:
            box["v"] = fn()
            box["ok"] = True
        except Exception as e:
            box["ok"] = False
            box["e"] = e
            box["tb"] = traceback.format_exc()
        finally:
            _handler_pending = max(0, _handler_pending - 1)
            ev.set()

    global _handler_pending
    runnable = _runnable_cls()(body)
    _live.append(runnable)
    if len(_live) > 64:
        del _live[:-32]
    _handler_pending += 1
    if _handler_pending > 8:
        _log("[ble] HandlerThread queue depth=%d" % _handler_pending)
    t0 = time.time()
    if not _handler.post(runnable):
        _handler_pending = max(0, _handler_pending - 1)
        raise RuntimeError("BLE HandlerThread rejected a job")
    if not ev.wait(timeout):
        _log("[ble] STALL: HandlerThread job timed out after %ss (pending=%s, beat_age=%.2fs)" % (
            timeout, _handler_pending,
            (time.time() - _handler_beat) if _handler_beat else -1))
        raise TimeoutError("BLE handler job timed out after %ss" % timeout)
    dt = time.time() - t0
    if dt > 1.0:
        _log("[ble] HandlerThread job slow %.2fs (pending=%s)" % (dt, _handler_pending))
    if not box.get("ok"):
        raise box.get("e") or RuntimeError("BLE handler job failed")
    return box.get("v")


def start_app_java_thread(target, name="boltcommander-ble"):
    """Start a Java thread that runs the Python target with the app ClassLoader.

    Do not call this from a worker that posts back onto the SDL activity
    thread during the pygame loop. In v1.6.5, constructing a PythonJavaClass
    Runnable and Thread.start() inside pump_android_jobs caused a native
    crash on Chromebook (faulthandler current thread in this function,
    worker in SpheroEduAPI.__enter__ / adapter init). Prefer a plain
    Python thread plus run_on_ble_handler() for JNI.
    """
    if not is_android():
        t = threading.Thread(target=target, name=name, daemon=True)
        t.start()
        return t
    init_android_bleak_jni()

    def body():
        _tls.on_app_java_thread = True
        _set_thread_loader()
        try:
            target()
        except Exception:
            traceback.print_exc()
            _log("java thread %s: %s" % (name, traceback.format_exc()))
        finally:
            _tls.on_app_java_thread = False

    def _start():
        runnable = _runnable_cls()(body)
        jt = autoclass_thread()(runnable, name)
        _live.append((runnable, jt))
        if len(_live) > 32:
            del _live[:-16]
        jt.start()
        return _JavaThreadWrap(jt)

    if _on_main() or getattr(_tls, "on_app_java_thread", False) or _on_ble_handler_thread():
        return _start()
    box = {}
    ev = threading.Event()

    def job():
        try:
            box["t"] = _start()
        except Exception as e:
            box["e"] = e
        finally:
            ev.set()

    _jobs.put(job)
    if not ev.wait(30):
        raise TimeoutError("timed out starting app Java thread (main thread not pumping jobs)")
    if "e" in box:
        raise box["e"]
    return box.get("t")


def autoclass_thread():
    from jnius import autoclass
    return autoclass("java.lang.Thread")


def run_with_app_classloader(fn):
    """Run fn where JNI FindClass can see APK classes.

    jnius FindClass on a native-attached Python thread uses the system
    ClassLoader, so this hops to the activity thread (job queue) when
    called from a worker such as the SCAN button's do_scan thread.
    """
    if not is_android():
        return fn()
    init_android_bleak_jni()
    if getattr(_tls, "on_app_java_thread", False) or _on_main() or _on_ble_handler_thread():
        _set_thread_loader()
        return fn()

    box = {}
    ev = threading.Event()

    def job():
        _set_thread_loader()
        try:
            box["v"] = fn()
            box["ok"] = True
        except Exception as e:
            box["ok"] = False
            box["e"] = e
            box["tb"] = traceback.format_exc()
        finally:
            ev.set()

    _jobs.put(job)
    if not ev.wait(120):
        raise TimeoutError("app ClassLoader job did not finish (is the main thread pumping?)")
    if not box.get("ok"):
        err = box.get("e") or RuntimeError("app ClassLoader job failed")
        raise err
    return box.get("v")


def _guard_java_method(cls, name, fn):
    def wrapped(*a, **k):
        try:
            return fn(*a, **k)
        except Exception:
            _log("JAVA->Python %s.%s: %s" % (cls.__name__, name, traceback.format_exc()))
            return None
    wrapped.__name__ = getattr(fn, "__name__", name)
    wrapped.__doc__ = getattr(fn, "__doc__", None)
    if hasattr(fn, "__dict__"):
        for key, val in fn.__dict__.items():
            try:
                setattr(wrapped, key, val)
            except Exception:
                pass
    for attr in ("__javasig__", "__javamethod__", "java_func"):
        if hasattr(fn, attr):
            try:
                setattr(wrapped, attr, getattr(fn, attr))
            except Exception:
                pass
    return wrapped


def _guard_class_java_methods(cls):
    if cls is None:
        return 0
    n = 0
    for name, fn in list(vars(cls).items()):
        if not callable(fn):
            continue
        if not (hasattr(fn, "__javasig__") or hasattr(fn, "__javamethod__")):
            continue
        setattr(cls, name, _guard_java_method(cls, name, fn))
        n += 1
    # jnius may have already snapshotted methods; update common tables.
    for table_name in ("__javamethods__", "_javamethods", "__java_methods__"):
        table = getattr(cls, table_name, None)
        if not isinstance(table, (list, tuple, dict)):
            continue
        try:
            if isinstance(table, dict):
                for key, fn in list(table.items()):
                    if callable(fn) and (hasattr(fn, "__javasig__") or hasattr(fn, "__javamethod__")):
                        table[key] = getattr(cls, getattr(fn, "__name__", key), fn)
            else:
                pass
        except Exception:
            pass
    _log("guarded %d Java->Python methods on %s" % (n, getattr(cls, "__name__", cls)))
    return n


def _patch_bleak_jni():
    """Hop bleak p4android JNI to the HandlerThread and swallow callback leaks."""
    global _patched_bleak
    if _patched_bleak or not is_android():
        return
    try:
        from bleak.backends.p4android import client, utils
    except Exception as e:
        _log("bleak p4android import for patch: %r" % e)
        return

    _guard_class_java_methods(getattr(client, "_PythonBluetoothGattCallback", None))
    try:
        from bleak.backends.p4android import scanner as p4scan
        _guard_class_java_methods(getattr(p4scan, "_PythonScanCallback", None))
    except Exception as e:
        _log("scan callback guard: %r" % e)

    orig_rs = utils.AsyncJavaCallbacks._result_state_unthreadsafe

    def safe_rs(self, *a, **k):
        try:
            return orig_rs(self, *a, **k)
        except Exception:
            _log("bleak result_state: " + traceback.format_exc())

    utils.AsyncJavaCallbacks._result_state_unthreadsafe = safe_rs

    orig_paw = utils.AsyncJavaCallbacks.perform_and_wait

    async def hopped_paw(self, dispatchApi, dispatchParams, resultApi, *args, **kwargs):
        label = resultApi if isinstance(resultApi, str) else str(resultApi)
        _crumb("connect: JNI %s" % label)

        def _api(*_a, **_k):
            return run_on_ble_handler(lambda: dispatchApi(*dispatchParams))

        return await orig_paw(self, _api, (), resultApi, *args, **kwargs)

    utils.AsyncJavaCallbacks.perform_and_wait = hopped_paw

    orig_cb_init = client._PythonBluetoothGattCallback.__init__

    def hopped_cb_init(self, bleak_client, loop):
        def _go():
            orig_cb_init(self, bleak_client, loop)
        _crumb("connect: construct PythonBluetoothGattCallback")
        run_on_ble_handler(_go)

    client._PythonBluetoothGattCallback.__init__ = hopped_cb_init

    # Do not read self.__gatt from a wrapper defined outside the class
    # (v1.6.6): it is name-mangled to _BleakClientP4Android__gatt.
    # Also replace start_notify/stop_notify: bleak 1.1.1's p4android
    # backend still uses characteristic.notification_descriptor, which
    # the generic BleakGATTCharacteristic no longer has (v1.6.7).
    _CCCD = "00002902-0000-1000-8000-00805f9b34fb"
    try:
        from bleak.backends.p4android import defs
        _CCCD = getattr(defs, "CLIENT_CHARACTERISTIC_CONFIGURATION_UUID", _CCCD) or _CCCD
    except Exception:
        from bleak.backends.p4android import defs  # still needed below

    def _gatt(backend):
        return getattr(backend, "_BleakClientP4Android__gatt", None)

    def _cccd(characteristic):
        desc = None
        getter = getattr(characteristic, "get_descriptor", None)
        if callable(getter):
            for key in (_CCCD, "00002902-0000-1000-8000-00805f9b34fb", 0x2902):
                try:
                    desc = getter(key)
                except Exception:
                    desc = None
                if desc is not None:
                    return desc
        for d in getattr(characteristic, "descriptors", None) or []:
            u = str(getattr(d, "uuid", "")).lower().replace("-", "")
            if u.endswith("2902") or "00002902" in str(getattr(d, "uuid", "")).lower():
                return d
        return None

    def _notify_payload(characteristic, enable):
        if not enable:
            return defs.BluetoothGattDescriptor.DISABLE_NOTIFICATION_VALUE
        props = [str(p).lower() for p in (getattr(characteristic, "properties", None) or [])]
        if "indicate" in props and "notify" not in props:
            return defs.BluetoothGattDescriptor.ENABLE_INDICATION_VALUE
        return defs.BluetoothGattDescriptor.ENABLE_NOTIFICATION_VALUE

    from bleak.exc import BleakError
    from bleak.backends.descriptor import BleakGATTDescriptor

    orig_write_desc = client.BleakClientP4Android.write_gatt_descriptor

    async def _write_desc(self, desc_specifier, data):
        # 1.1.1 services.get_descriptor() only accepts an int handle. Resolve
        # UUID / BleakGATTDescriptor first so notify can pass the CCCD object.
        descriptor = desc_specifier
        if not isinstance(descriptor, BleakGATTDescriptor):
            descriptor = None
            if isinstance(desc_specifier, int) and self.services is not None:
                descriptor = self.services.get_descriptor(desc_specifier)
            if descriptor is None and self.services is not None:
                for ch in self.services.characteristics.values():
                    got = ch.get_descriptor(desc_specifier)
                    if got is not None:
                        descriptor = got
                        break
        if descriptor is None:
            raise BleakError("Descriptor %s was not found!" % desc_specifier)
        return await orig_write_desc(self, descriptor, data)

    client.BleakClientP4Android.write_gatt_descriptor = _write_desc

    async def _start_notify(self, characteristic, callback, **kwargs):
        def _logged(data, orig=callback, uuid=getattr(characteristic, "uuid", "?"), handle=getattr(characteristic, "handle", "?")):
            return orig(data)
        self._subscriptions[characteristic.handle] = _logged
        gatt = _gatt(self)
        if gatt is None:
            raise BleakError("Not connected")
        ok = run_on_ble_handler(
            lambda: gatt.setCharacteristicNotification(characteristic.obj, True)
        )
        if not ok:
            raise BleakError(
                "Failed to enable notification for characteristic %s" % characteristic.uuid
            )
        desc = _cccd(characteristic)
        if desc is None:
            raise BleakError(
                "CCCD (0x2902) not found for characteristic %s" % characteristic.uuid
            )
        _crumb("connect: start_notify %s" % getattr(characteristic, "uuid", "?"))
        await self.write_gatt_descriptor(desc, _notify_payload(characteristic, True))

    async def _stop_notify(self, characteristic):
        desc = _cccd(characteristic)
        if desc is None:
            raise BleakError(
                "CCCD (0x2902) not found for characteristic %s" % characteristic.uuid
            )
        await self.write_gatt_descriptor(desc, _notify_payload(characteristic, False))
        gatt = _gatt(self)
        if gatt is not None:
            ok = run_on_ble_handler(
                lambda: gatt.setCharacteristicNotification(characteristic.obj, False)
            )
            if not ok:
                raise BleakError(
                    "Failed to disable notification for characteristic %s" % characteristic.uuid
                )
        self._subscriptions.pop(characteristic.handle, None)

    client.BleakClientP4Android.start_notify = _start_notify
    client.BleakClientP4Android.stop_notify = _stop_notify
    _log("patched p4android start_notify/stop_notify to use CCCD 0x2902")

    def _java_bytes(value):
        if value is None:
            return bytearray()
        if isinstance(value, (bytes, bytearray, memoryview)):
            return bytearray(value)
        if isinstance(value, (list, tuple)):
            return bytearray((int(x) & 0xFF) for x in value)
        for conv in (
            lambda: bytearray(value.tolist()),
            lambda: bytearray(bytes(value)),
            lambda: bytearray((int(x) & 0xFF) for x in list(value)),
        ):
            try:
                return conv()
            except Exception:
                continue
        _log("could not convert notify/write value %r %s" % (type(value), value))
        return bytearray()

    orig_changed = client._PythonBluetoothGattCallback.onCharacteristicChanged

    def _on_changed(self, handle, value):
        try:
            handle = int(handle)
        except Exception:
            pass
        data = _java_bytes(value)
        subs = getattr(self._client, "_subscriptions", {}) or {}
        cb = subs.get(handle)
        if cb is None:
            for k, v in list(subs.items()):
                try:
                    if int(k) == int(handle):
                        cb = v
                        break
                except Exception:
                    continue
        if cb is None:
            _log("[ble] notify handle=%s len=%d but no subscription (have %s)"
                 % (handle, len(data), list(subs.keys())))
            return
        _log_traffic("notify", "handle=%s len=%d" % (handle, len(data)))

        def _run(cb=cb, data=data):
            try:
                cb(data)
            except TypeError:
                # User callback might still be (sender, data)
                try:
                    cb(None, data)
                except Exception:
                    _log("notify callback: " + traceback.format_exc())
            except Exception:
                _log("notify callback: " + traceback.format_exc())

        try:
            self._loop.call_soon_threadsafe(_run)
        except Exception:
            _log("notify dispatch: " + traceback.format_exc())

    # Keep jnius method metadata so Java can still find the callback.
    if hasattr(orig_changed, "__dict__"):
        _on_changed.__dict__.update(orig_changed.__dict__)
    for attr in ("__javasig__", "__javamethod__", "java_func"):
        if hasattr(orig_changed, attr):
            try:
                setattr(_on_changed, attr, getattr(orig_changed, attr))
            except Exception:
                pass
    _on_changed.__name__ = "onCharacteristicChanged"
    client._PythonBluetoothGattCallback.onCharacteristicChanged = _on_changed
    _prev_cb_init = client._PythonBluetoothGattCallback.__init__

    def _cb_init_bind(self, bleak_client, loop):
        _prev_cb_init(self, bleak_client, loop)
        # Bind on the instance too, in case jnius already snapshotted the class.
        self.onCharacteristicChanged = _on_changed.__get__(self, type(self))

    client._PythonBluetoothGattCallback.__init__ = _cb_init_bind

    orig_write_char = client.BleakClientP4Android.write_gatt_char

    async def _write_gatt_char(self, characteristic, data, response):
        """Write on the HandlerThread. Prefer not waiting for a GATT write
        callback when using write-without-response — Android often never
        delivers onCharacteristicWrite for WRITE_TYPE_NO_RESPONSE, which
        would stall spherov2's packet thread after a successful connect.
        """
        from bleak.backends.p4android import defs
        gatt = _gatt(self)
        callbacks = getattr(self, "_BleakClientP4Android__callbacks", None)
        if gatt is None:
            raise BleakError("Not connected")
        payload = _java_bytes(data)
        write_type = (
            defs.BluetoothGattCharacteristic.WRITE_TYPE_DEFAULT
            if response
            else defs.BluetoothGattCharacteristic.WRITE_TYPE_NO_RESPONSE
        )
        uuid = getattr(characteristic, "uuid", "?")
        handle = getattr(characteristic, "handle", "?")
        _log_traffic("write", "gatt %s handle=%s len=%d response=%s" % (uuid, handle, len(payload), response))

        def do_write():
            obj = characteristic.obj
            try:
                obj.setWriteType(write_type)
            except Exception:
                pass
            # Android 13+ (API 33): writeCharacteristic(char, byte[], writeType) -> int
            try:
                status = gatt.writeCharacteristic(obj, payload, write_type)
                if status is True or status == 0 or status == defs.BluetoothGatt.GATT_SUCCESS:
                    return True
                if status is False:
                    return False
                _log("[ble] writeCharacteristic(API33) status=%s for %s" % (status, uuid))
                return status == 0
            except Exception as e:
                _log("[ble] API33 writeCharacteristic not used: %s" % e)
            try:
                obj.setValue(payload)
            except Exception as e:
                _log("[ble] setValue failed: %s" % e)
                raise
            return bool(gatt.writeCharacteristic(obj))

        if response and callbacks is not None:
            await callbacks.perform_and_wait(
                dispatchApi=lambda *a, **k: do_write(),
                dispatchParams=(),
                resultApi=("onCharacteristicWrite", characteristic.handle),
            )
        else:
            ok = run_on_ble_handler(do_write)
            if not ok:
                raise BleakError("writeCharacteristic failed for %s" % uuid)
        # Success is included in the rate-limited traffic summary.

    client.BleakClientP4Android.write_gatt_char = _write_gatt_char
    _log("patched p4android write_gatt_char and notify dispatch")

    _patched_bleak = True
    _log("bleak p4android JNI calls routed through BLE HandlerThread")


def _install_java_crash_handler():
    """Write a fsync'd note if a Java thread dies, then chain to the previous handler."""
    global _java_crash_handler
    if not is_android() or _java_crash_handler is not None:
        return
    try:
        from jnius import PythonJavaClass, java_method, autoclass
    except Exception as e:
        _log("java crash handler import: %r" % e)
        return

    Thread = autoclass("java.lang.Thread")
    prev = None
    try:
        prev = Thread.getDefaultUncaughtExceptionHandler()
    except Exception:
        prev = None

    class CrashHandler(PythonJavaClass):
        __javainterfaces__ = ["java/lang/Thread$UncaughtExceptionHandler"]

        def __init__(self, previous):
            super().__init__()
            self._previous = previous

        @java_method("(Ljava/lang/Thread;Ljava/lang/Throwable;)V")
        def uncaughtException(self, thread, ex):
            try:
                detail = "JAVA CRASH on %s: %s" % (thread, ex)
                try:
                    StringWriter = autoclass("java.io.StringWriter")
                    PrintWriter = autoclass("java.io.PrintWriter")
                    sw = StringWriter()
                    ex.printStackTrace(PrintWriter(sw))
                    detail = "JAVA CRASH on %s:\n%s" % (thread, sw.toString())
                except Exception:
                    pass
                _crumb("java uncaught: %s" % ex)
                try:
                    from droid_commander import write_crash_dump
                    write_crash_dump(detail)
                except Exception:
                    _log(detail)
            except Exception:
                pass
            try:
                if self._previous is not None:
                    self._previous.uncaughtException(thread, ex)
            except Exception:
                pass

    handler = CrashHandler(prev)
    _live.append(handler)
    Thread.setDefaultUncaughtExceptionHandler(handler)
    _java_crash_handler = handler
    _log("Java uncaught-exception handler installed")
