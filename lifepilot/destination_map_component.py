"""Click-to-select destination map using Leaflet and OpenStreetMap tiles."""

import streamlit as st


_HTML = """
<div class="destination-picker">
  <p id="destination-map-status" role="status" aria-live="polite">
    Loading the map…
  </p>
  <div id="destination-map" aria-label="Select a destination point on the map"></div>
</div>
"""

_CSS = """
.destination-picker {
  display: block;
  width: 100%;
  max-width: 100%;
  min-width: 0;
  box-sizing: border-box;
  overflow: hidden;
  font: inherit;
  color: var(--st-text-color);
}
.destination-picker p { margin: .25rem 0 .5rem; }
#destination-map {
  display: block;
  position: relative;
  width: 100%;
  max-width: 100%;
  min-width: 0;
  height: 380px;
  box-sizing: border-box;
  overflow: hidden;
  border-radius: .5rem;
  z-index: 0;
}
.leaflet-container {
  width: 100%;
  height: 100%;
  max-width: none;
  overflow: hidden;
  background: #e7e7e7;
  line-height: normal;
  touch-action: pan-x pan-y;
}
.leaflet-container img {
  max-width: none !important;
  max-height: none !important;
}
.leaflet-tile { width: 256px; height: 256px; }
"""

_JS = r"""
export default function ({ parentElement, data, setTriggerValue }) {
  const mapElement = parentElement.querySelector("#destination-map");
  const status = parentElement.querySelector("#destination-map-status");
  const leafletCssUrl = "https://unpkg.com/leaflet@1.9.4/dist/leaflet.css";
  const leafletJsUrl = "https://unpkg.com/leaflet@1.9.4/dist/leaflet.js";

  function ensureLeafletStyles() {
    const existing = parentElement.querySelector(`link[href="${leafletCssUrl}"]`);
    if (existing?.sheet) return Promise.resolve();
    return new Promise((resolve, reject) => {
      const link = existing || document.createElement("link");
      link.rel = "stylesheet";
      link.href = leafletCssUrl;
      link.onload = resolve;
      link.onerror = () => reject(new Error("Map styles could not be loaded."));
      if (!existing) {
        // Keep Leaflet's styles inside the component's isolated style root.
        parentElement.appendChild(link);
      }
    });
  }

  function loadLeaflet() {
    return ensureLeafletStyles().then(() => {
      if (window.L) return window.L;
      if (window.__lifepilotLeafletPromise) return window.__lifepilotLeafletPromise;
      window.__lifepilotLeafletPromise = new Promise((resolve, reject) => {
      const script = document.createElement("script");
      script.src = leafletJsUrl;
      script.onload = () => resolve(window.L);
      script.onerror = () => reject(new Error("Map library could not be loaded."));
      document.head.appendChild(script);
      });
      return window.__lifepilotLeafletPromise;
    });
  }

  loadLeaflet().then((L) => {
    // Leaflet's default marker images are relative URLs. In Streamlit's
    // isolated component document those URLs may point at the wrong origin,
    // so use a self-contained SVG for both normal and retina displays.
    const markerSvg = `<svg xmlns="http://www.w3.org/2000/svg" width="32" height="42" viewBox="0 0 32 42"><path d="M16 1C7.7 1 1 7.7 1 16c0 10.5 15 25 15 25s15-14.5 15-25C31 7.7 24.3 1 16 1z" fill="#ff7b80" stroke="#ffffff" stroke-width="2"/><circle cx="16" cy="16" r="5" fill="#ffffff"/></svg>`;
    const markerImage = `data:image/svg+xml;charset=UTF-8,${encodeURIComponent(markerSvg)}`;
    L.Icon.Default.mergeOptions({
      iconUrl: markerImage,
      iconRetinaUrl: markerImage,
      shadowUrl: null,
      iconSize: [32, 42],
      iconAnchor: [16, 42],
      shadowSize: null,
    });

    let map = parentElement.__lifepilotDestinationMap;
    let marker = parentElement.__lifepilotDestinationMarker;
    if (!map) {
      map = L.map(mapElement).setView([13.0827, 80.2707], 11);
      L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
        maxZoom: 19,
        attribution: "&copy; <a href=\"https://www.openstreetmap.org/copyright\">OpenStreetMap contributors</a>",
      }).addTo(map);
      map.on("click", (event) => {
        const point = {
          latitude: event.latlng.lat,
          longitude: event.latlng.lng,
        };
        if (marker) marker.setLatLng(event.latlng);
        else {
          marker = L.marker(event.latlng).addTo(map);
          parentElement.__lifepilotDestinationMarker = marker;
        }
        parentElement.__lifepilotDestinationPoint = point;
        status.textContent = `Selected point: ${point.latitude.toFixed(6)}, ${point.longitude.toFixed(6)}. Click another point to change it.`;
        setTriggerValue("destination_point", point);
      });
      parentElement.__lifepilotDestinationMap = map;

      // Streamlit expanders can initialize this component while hidden. Refresh
      // Leaflet after visibility/layout changes so it requests a complete tile grid.
      let resizeFrame = null;
      const refreshMapSize = () => {
        if (resizeFrame !== null) cancelAnimationFrame(resizeFrame);
        resizeFrame = requestAnimationFrame(() => {
          resizeFrame = requestAnimationFrame(() => {
            map.invalidateSize({ pan: false, debounceMoveend: true });
          });
        });
      };
      if (typeof ResizeObserver !== "undefined") {
        const resizeObserver = new ResizeObserver(refreshMapSize);
        resizeObserver.observe(mapElement);
        parentElement.__lifepilotDestinationResizeObserver = resizeObserver;
      }
      if (typeof IntersectionObserver !== "undefined") {
        const visibilityObserver = new IntersectionObserver((entries) => {
          if (entries.some((entry) => entry.isIntersecting)) refreshMapSize();
        });
        visibilityObserver.observe(mapElement);
        parentElement.__lifepilotDestinationVisibilityObserver = visibilityObserver;
      }
      map.whenReady(refreshMapSize);
      document.addEventListener("visibilitychange", () => {
        if (!document.hidden) refreshMapSize();
      });
    }

    const selected = data?.selected_point;
    if (selected && Number.isFinite(selected.latitude) && Number.isFinite(selected.longitude)) {
      const point = [selected.latitude, selected.longitude];
      if (marker) marker.setLatLng(point);
      else {
        marker = L.marker(point).addTo(map);
        parentElement.__lifepilotDestinationMarker = marker;
      }
      parentElement.__lifepilotDestinationPoint = {
        latitude: selected.latitude,
        longitude: selected.longitude,
      };
      status.textContent = `Selected point: ${selected.latitude.toFixed(6)}, ${selected.longitude.toFixed(6)}. Click another point to change it.`;
    } else {
      status.textContent = "Pan and zoom to the destination, then click the intended point.";
    }
    // Also refresh when Streamlit updates component data or opens its expander.
    requestAnimationFrame(() => map.invalidateSize({ pan: false }));
  }).catch(() => {
    status.textContent = "The map could not load. Check your internet connection, then retry or use text search.";
  });
}
"""


_DESTINATION_MAP_COMPONENT = st.components.v2.component(
    name="lifepilot_destination_map_picker",
    html=_HTML,
    css=_CSS,
    js=_JS,
)


def render_destination_map_picker(*, selected_point: object, key: str):
    """Render an interactive map and return coordinates only after a map click."""
    return _DESTINATION_MAP_COMPONENT(
        data={"selected_point": selected_point},
        on_destination_point_change=lambda: None,
        key=key,
        width="stretch",
        height=460,
    )
