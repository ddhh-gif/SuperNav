"""Reuse the previous navigation-image history policy and HTTP fallback."""

import json
import sys

from supernav.runtime import image_prune_proxy


VIEWS = {"Front view", "Right view", "Back view", "Left view"}
base_prune = image_prune_proxy.prune_stale_images


def surround_indices(item):
    if not isinstance(item, dict) or item.get("type") != "function_call_output":
        return {}
    output = item.get("output")
    if not isinstance(output, list):
        return {}
    return {
        index: caption["text"]
        for index, (caption, image) in enumerate(zip(output, output[1:]), start=1)
        if isinstance(caption, dict)
        and caption.get("type") == "input_text"
        and caption.get("text") in VIEWS
        and image_prune_proxy._is_image_part(image)
    }


def prune_navigation_images(payload, *, keep_latest_items, placeholder):
    items = payload["input"]
    observations = {
        index: views for index, item in enumerate(items)
        if (views := surround_indices(item))
    }
    if not observations:
        return base_prune(payload, keep_latest_items=keep_latest_items, placeholder=placeholder)

    counts = [image_prune_proxy._count_image_parts(item) for item in items]
    indices = list(observations)
    recent_fronts = set(indices[-11:-1])
    dropped = 0
    for index in indices[:-1]:
        for part, view in observations[index].items():
            if index in recent_fronts and view == "Front view":
                continue
            items[index]["output"][part] = {"type": "input_text", "text": placeholder}
            dropped += 1

    print(json.dumps({
        "request_format": "responses-input",
        "navigation_observations": len(indices),
        "history_fronts_retained": sum(
            "Front view" in observations[index].values() for index in recent_fronts
        ),
        "latest_views": list(observations[indices[-1]].values()),
        "navigation_images_dropped": dropped,
    }), file=sys.stderr, flush=True)
    return payload, {"kept": sum(counts) - dropped, "dropped": dropped,
                     "image_items": sum(count > 0 for count in counts)}


class Table2ProxyHandler(image_prune_proxy._PruneProxyHandler):
    def _handle(self):
        if self.headers.get("Upgrade", "").lower() == "websocket":
            self.protocol_version = "HTTP/1.1"
            self.send_response(426)
            self.send_header("Content-Length", "0")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            self._log(f"{self.command} {self.path} -> 426 (HTTP/1.1; use Responses over HTTP)")
            return
        super()._handle()

    def _log(self, message):
        encoding = self.headers.get("Content-Encoding", "identity")
        super()._log(f"{message} content_encoding={encoding}")


image_prune_proxy._PruneProxyHandler = Table2ProxyHandler
image_prune_proxy.prune_stale_images = prune_navigation_images
raise SystemExit(image_prune_proxy.main())
