import logging
import ctypes
from ctypes import wintypes

logger = logging.getLogger("GhostAI.CaptureGuard")

WDA_NONE = 0x00000000
WDA_MONITOR = 0x00000001
WDA_EXCLUDEFROMCAPTURE = 0x00000011  # 17 (Win10 version 2004+)

def get_protection_status(hwnd: int) -> tuple[bool, str]:
    """
    Applies display affinity to prevent window from being captured in screen shares/recordings,
    while respecting Windows security APIs and user/policy permissions.
    
    Returns:
        (success: bool, status_description: str)
    """
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        
        if not hasattr(user32, "SetWindowDisplayAffinity"):
            msg = "SetWindowDisplayAffinity is not supported on this platform version."
            logger.info("[-] " + msg)
            return False, msg
            
        user32.SetWindowDisplayAffinity.argtypes = [ctypes.c_void_p, wintypes.DWORD]
        user32.SetWindowDisplayAffinity.restype = wintypes.BOOL
        
        hwnd_ptr = ctypes.c_void_p(hwnd)
        # Try applying WDA_EXCLUDEFROMCAPTURE (17)
        success = user32.SetWindowDisplayAffinity(hwnd_ptr, WDA_EXCLUDEFROMCAPTURE)
        if success:
            msg = "Window display affinity set to WDA_EXCLUDEFROMCAPTURE."
            logger.info("[+] " + msg)
            return True, msg
            
        err = ctypes.get_last_error()
        logger.info(f"[-] WDA_EXCLUDEFROMCAPTURE failed with error {err}. Attempting fallback to WDA_MONITOR...")
        
        # Fallback to WDA_MONITOR (1)
        success = user32.SetWindowDisplayAffinity(hwnd_ptr, WDA_MONITOR)
        if success:
            msg = "Window display affinity set to WDA_MONITOR."
            logger.info("[+] " + msg)
            return True, msg
            
        err = ctypes.get_last_error()
        if err == 5:
            msg = "Display protection restricted by current security policy or active environment."
        else:
            msg = f"Display protection unavailable (Win32 Error: {err}). Operating in standard mode."
        logger.warning(f"[-] {msg}")
        return False, msg
    except Exception as e:
        msg = f"Exception configuring display affinity: {e}"
        logger.error(f"[-] {msg}")
        return False, msg

def protect_window(hwnd: int) -> bool:
    """
    Backward-compatible wrapper returning boolean success.
    """
    success, _ = get_protection_status(hwnd)
    return success
