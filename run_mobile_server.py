"""
Headless Mobile Gateway Server entry point for NeonRoute.
"""

import sys
import logging
import uvicorn

from mobile_server.config import resolve_ssl_files, settings
from mobile_server.dependencies import shutdown_mobile_runtime


def setup_logging():
    from logging.handlers import TimedRotatingFileHandler
    from config import LOGS_DIR

    handlers = [logging.StreamHandler(sys.stdout)]
    try:
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        handlers.append(
            TimedRotatingFileHandler(
                LOGS_DIR / "neonroute.log",
                when="midnight",
                interval=1,
                backupCount=7,
                encoding="utf-8",
            )
        )
    except Exception:
        pass

    logging.basicConfig(
        level=logging.INFO,
        format="[%(asctime)s] [%(levelname)s] [%(name)s]: %(message)s",
        handlers=handlers,
    )


def main():
    setup_logging()
    logger = logging.getLogger("NeonRoute.MobileServer")
    cert_path, key_path, ssl_warning = resolve_ssl_files()
    if ssl_warning:
        logger.warning(f"[MobileServer] {ssl_warning}")

    scheme = "https" if (cert_path and key_path) else "http"
    logger.info("Starting NeonRoute Headless Mobile Server...")
    logger.info(f"Target address: {scheme}://{settings.HOST}:{settings.PORT}")

    run_kwargs = dict(
        host=settings.HOST,
        port=settings.PORT,
        reload=False,
        workers=1,
        log_level="info",
        access_log=False,
    )
    if cert_path and key_path:
        run_kwargs["ssl_certfile"] = cert_path
        run_kwargs["ssl_keyfile"] = key_path

    try:
        uvicorn.run("mobile_server.api:app", **run_kwargs)
    except KeyboardInterrupt:
        logger.info("Mobile server stopped by user (KeyboardInterrupt).")
    except Exception as exc:
        logger.critical(f"Server encountered an unexpected error: {exc}", exc_info=True)
        sys.exit(1)
    finally:
        shutdown_mobile_runtime()


if __name__ == "__main__":
    main()
