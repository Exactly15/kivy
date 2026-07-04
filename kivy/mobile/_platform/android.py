"""Android implementation of the kivy.mobile platform API.

Uses ``jnius`` (pyjnius) to call Android Java APIs directly from Python.
All values are returned in Android density-independent pixels (dp), which
map 1:1 to Kivy layout coordinates on Android.

Keyboard height change detection is implemented via an
``OnGlobalLayoutListener`` registered on the DecorView's ViewTreeObserver.
Android has no single push notification for keyboard events (unlike iOS
NSNotificationCenter), so we infer changes by polling
``android.get_keyboard_height()`` on every global layout pass and firing
registered callbacks only when the value actually changes.

Safe area insets use ``WindowInsetsCompat`` from AndroidX, which works
consistently across API levels. On devices below API 29, gesture-navigation
insets are not available and the function gracefully falls back to system-bar
insets only.

This module is imported automatically by ``kivy.mobile`` when
``kivy.utils.platform == 'android'``.  Do not import it directly.
"""

from __future__ import annotations

import warnings

# ---------------------------------------------------------------------------
# Lazy jnius imports — jnius is only available inside a running APK,
# so we import inside each function and catch ImportError for desktop CI runs.
# ---------------------------------------------------------------------------


def _get_activity():
    """Return the current Android Activity instance."""
    from jnius import autoclass  # noqa: PLC0415
    PythonActivity = autoclass('org.kivy.android.PythonActivity')
    return PythonActivity.mActivity


# ---------------------------------------------------------------------------
# Tier-1 API
# ---------------------------------------------------------------------------


def get_scale() -> float:
    """Display density scale factor (Android ``DisplayMetrics.density``).

    This is the ratio of physical pixels to density-independent pixels (dp).
    For example, a "xxhdpi" device returns 3.0 — meaning 3 real pixels per
    1 dp unit.
    """
    try:
        activity = _get_activity()
        metrics = activity.getResources().getDisplayMetrics()
        return float(metrics.density)
    except Exception:
        return 1.0


def get_dpi() -> float:
    """Physical screen DPI (dots per inch).

    Returns the true horizontal DPI (``DisplayMetrics.xdpi``) when it is a
    valid positive value.  Falls back to the logical density bucket
    (``DisplayMetrics.densityDpi``) if xdpi is unavailable — this covers
    emulators and some virtual displays that do not report physical DPI.
    """
    try:
        activity = _get_activity()
        metrics = activity.getResources().getDisplayMetrics()
        xdpi = float(metrics.xdpi)
        if xdpi > 0:
            return xdpi
        return float(metrics.densityDpi)
    except Exception:
        return 96.0


def get_density() -> float:
    """Logical pixel density — alias for :func:`get_scale`."""
    return get_scale()


def get_safe_area() -> dict[str, float]:
    """Safe-area insets in density-independent pixels.

    Returns ``{"top", "left", "bottom", "right"}``.

    Combines display-cutout insets (notch / camera punch-hole) with
    system-bar insets (status bar, navigation bar) by taking the maximum of
    each edge, so the result always describes the full region that overlaps
    any system UI.

    Uses ``WindowInsetsCompat`` from AndroidX, which normalises behaviour
    across API levels. On API < 29 the ``displayCutout`` inset type is not
    available; the function falls back gracefully to system-bar insets alone.
    """
    zero = {"top": 0.0, "left": 0.0, "bottom": 0.0, "right": 0.0}
    try:
        from jnius import autoclass  # noqa: PLC0415
        activity = _get_activity()
        decor_view = activity.getWindow().getDecorView()

        ViewCompat = autoclass('androidx.core.view.ViewCompat')
        WIC = autoclass('androidx.core.view.WindowInsetsCompat')
        WICType = autoclass('androidx.core.view.WindowInsetsCompat$Type')

        insets = ViewCompat.getRootWindowInsets(decor_view)
        if insets is None:
            return zero

        sys_insets = insets.getInsets(WICType.systemBars())

        # displayCutout() is available from WindowInsetsCompat API 28+.
        # Attempt it; fall back to zero cutout on older API levels.
        try:
            cutout_insets = insets.getInsets(WICType.displayCutout())
        except Exception:
            cutout_insets = None

        def _max(a, b, attr):
            va = getattr(a, attr, 0) if a is not None else 0
            vb = getattr(b, attr, 0) if b is not None else 0
            return float(max(va, vb))

        return {
            "top":    _max(cutout_insets, sys_insets, "top"),
            "left":   _max(cutout_insets, sys_insets, "left"),
            "bottom": _max(cutout_insets, sys_insets, "bottom"),
            "right":  _max(cutout_insets, sys_insets, "right"),
        }
    except Exception:
        return zero


# ---------------------------------------------------------------------------
# Keyboard height — OnGlobalLayoutListener on DecorView
# ---------------------------------------------------------------------------

_keyboard_height: float = 0.0
_kb_subscribers: list = []
_layout_listener = None   # Strong reference — must outlive the app


def _install_keyboard_observer() -> None:
    """Register an OnGlobalLayoutListener on the window's DecorView.

    Android has no dedicated "keyboard shown/hidden" notification.  Instead,
    every time the window layout changes (including when the soft keyboard
    appears or disappears) ``onGlobalLayout`` fires.  We call
    ``android.get_keyboard_height()`` on each firing and notify subscribers
    only when the value actually changes — this avoids flooding callbacks on
    unrelated layout events (e.g. rotation, dialog open).

    The listener is installed on the UI thread via
    ``android.runnable.run_on_ui_thread`` to satisfy Android's thread-safety
    requirements for ViewTreeObserver operations.
    """
    global _layout_listener

    try:
        from jnius import PythonJavaClass, java_method, autoclass  # noqa: PLC0415
        from android.runnable import run_on_ui_thread  # noqa: PLC0415

        class _KivyMobileLayoutListener(PythonJavaClass):
            """Java interface implementation that fires on every layout pass."""

            __javainterfaces__ = [
                'android/view/ViewTreeObserver$OnGlobalLayoutListener'
            ]

            def __init__(self):
                super().__init__()
                self._last_height = 0.0

            @java_method('()V')
            def onGlobalLayout(self):  # noqa: N802  (Java naming convention)
                global _keyboard_height
                try:
                    import android  # noqa: PLC0415
                    h = float(android.get_keyboard_height())
                except Exception:
                    return

                if h == self._last_height:
                    return  # No change — skip callbacks

                self._last_height = h
                _keyboard_height = h
                for cb in list(_kb_subscribers):
                    try:
                        cb(h)
                    except Exception:
                        pass

        activity = _get_activity()
        decor_view = activity.getWindow().getDecorView()

        @run_on_ui_thread
        def _attach():
            global _layout_listener
            _layout_listener = _KivyMobileLayoutListener()
            (decor_view
             .getViewTreeObserver()
             .addOnGlobalLayoutListener(_layout_listener))

        _attach()

    except Exception as exc:
        warnings.warn(
            f"kivy.mobile: Android keyboard observer setup failed: {exc}",
            RuntimeWarning,
            stacklevel=1,
        )


def get_keyboard_height() -> float:
    """Current software keyboard height in dp (0.0 when hidden)."""
    return _keyboard_height


def subscribe_keyboard_height(callback) -> None:
    """Register *callback(height: float)* for keyboard height changes.

    The callback is invoked each time the soft keyboard appears, resizes,
    or hides.  It receives 0.0 when the keyboard is hidden.  It is safe to
    update Kivy properties directly inside the callback — the listener fires
    on the Android UI / Kivy main thread.
    """
    _kb_subscribers.append(callback)


# ---------------------------------------------------------------------------
# Tier-2 API — Android extras
# ---------------------------------------------------------------------------


def get_display_cutout() -> list[dict] | None:
    """Physical display-cutout bounding rectangles (notch / punch-hole).

    Returns a list of dicts, one per cutout region::

        [{"left": float, "top": float, "right": float, "bottom": float}, ...]

    Returns ``None`` if the device has no cutout or if the API is unavailable
    (requires API 28+ / Android 9+).

    Unlike :func:`get_safe_area`, which returns *insets* (margins to avoid),
    this returns the *exact pixel rectangles* of each cutout — useful when
    you need precise geometry rather than just safe margins.
    """
    try:
        activity = _get_activity()
        window = activity.getWindow()
        decor_view = window.getDecorView()

        # DisplayCutout is only accessible via WindowInsets on API 28+.
        # getRootWindowInsets() on the decor view is the recommended path.
        root_insets = decor_view.getRootWindowInsets()
        if root_insets is None:
            return None

        cutout = root_insets.getDisplayCutout()
        if cutout is None:
            return None  # Device has no cutout

        bounding_rects = cutout.getBoundingRects()
        result = []
        for rect in bounding_rects:
            result.append({
                "left":   float(rect.left),
                "top":    float(rect.top),
                "right":  float(rect.right),
                "bottom": float(rect.bottom),
            })
        return result if result else None

    except Exception:
        return None


def get_system_bar_insets() -> dict | None:
    """Status-bar and navigation-bar insets separated.

    Returns::

        {
            "status_bar": {"top": float, "left": float,
                           "bottom": float, "right": float},
            "nav_bar":    {"top": float, "left": float,
                           "bottom": float, "right": float},
        }

    Returns ``None`` if insets cannot be read (e.g. no DecorView yet).

    Unlike :func:`get_safe_area`, which merges everything into a single
    inset dict, this function lets callers distinguish between the status bar
    (top of screen) and the navigation bar (bottom / sides) independently.
    """
    try:
        from jnius import autoclass  # noqa: PLC0415
        activity = _get_activity()
        decor_view = activity.getWindow().getDecorView()

        ViewCompat = autoclass('androidx.core.view.ViewCompat')
        WICType = autoclass('androidx.core.view.WindowInsetsCompat$Type')

        insets = ViewCompat.getRootWindowInsets(decor_view)
        if insets is None:
            return None

        status = insets.getInsets(WICType.statusBars())
        nav = insets.getInsets(WICType.navigationBars())

        def _to_dict(ins):
            return {
                "top":    float(ins.top),
                "left":   float(ins.left),
                "bottom": float(ins.bottom),
                "right":  float(ins.right),
            }

        return {
            "status_bar": _to_dict(status),
            "nav_bar":    _to_dict(nav),
        }

    except Exception:
        return None


# ---------------------------------------------------------------------------
# Module init
# ---------------------------------------------------------------------------

_install_keyboard_observer()
