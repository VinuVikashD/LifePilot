"""Interactive Leaflet view for confirmed TomTom route geometries."""

import streamlit as st


_HTML = '<div id="lifepilot-route-map-status" role="status"></div><div id="lifepilot-route-map"></div>'
_CSS = """
#lifepilot-route-map { height: 390px; width: 100%; max-width: 100%; min-width: 0;
  overflow: hidden; border-radius: .5rem; background: #e7e7e7; }
#lifepilot-route-map-status { min-height: 1.2rem; margin-bottom: .35rem; }
.leaflet-container { height: 100%; width: 100%; max-width: none; line-height: normal; }
.leaflet-container img { max-width: none !important; max-height: none !important; }
.leaflet-tile { width: 256px; height: 256px; }
.lifepilot-map-legend { background: var(--st-background-color, white); padding: 8px 10px;
  border-radius: 6px; box-shadow: 0 1px 5px #0004; font: 12px sans-serif; }
.lifepilot-map-legend button { display:block; width:100%; border:0; background:transparent;
  text-align:left; padding:3px; cursor:pointer; color:inherit; }
"""
_JS = r"""
export default function ({ parentElement, data, setTriggerValue }) {
  const mapElement = parentElement.querySelector("#lifepilot-route-map");
  const status = parentElement.querySelector("#lifepilot-route-map-status");
  const cssUrl = "https://unpkg.com/leaflet@1.9.4/dist/leaflet.css";
  const jsUrl = "https://unpkg.com/leaflet@1.9.4/dist/leaflet.js";
  function loadStyles() {
    if (parentElement.querySelector(`link[href="${cssUrl}"]`)) return Promise.resolve();
    return new Promise((resolve, reject) => {
      const link = document.createElement("link"); link.rel="stylesheet"; link.href=cssUrl;
      link.onload=resolve; link.onerror=()=>reject(new Error("styles unavailable"));
      parentElement.appendChild(link);
    });
  }
  function loadLeaflet() {
    return loadStyles().then(() => {
      if (window.L) return window.L;
      if (!window.__lifepilotLeafletPromise) window.__lifepilotLeafletPromise = new Promise((resolve,reject)=>{
        const script=document.createElement("script"); script.src=jsUrl;
        script.onload=()=>resolve(window.L); script.onerror=()=>reject(new Error("Leaflet unavailable"));
        document.head.appendChild(script);
      });
      return window.__lifepilotLeafletPromise;
    });
  }
  loadLeaflet().then(L => {
    const safeText = value => String(value ?? "").replace(/[&<>\"']/g, char => ({
      "&":"&amp;", "<":"&lt;", ">":"&gt;", "\"":"&quot;", "'":"&#39;"
    }[char]));
    let map = parentElement.__lifepilotRouteMap;
    if (!map) {
      map = L.map(mapElement, { scrollWheelZoom: true });
      L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
        maxZoom: 19,
        attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap contributors</a>'
      }).addTo(map);
      parentElement.__lifepilotRouteMap = map;
      const resize = () => requestAnimationFrame(() => map.invalidateSize({pan:false}));
      if (typeof ResizeObserver !== "undefined") {
        const observer = new ResizeObserver(resize); observer.observe(mapElement);
        parentElement.__lifepilotRouteMapObserver = observer;
      }
      map.whenReady(resize);
    }
    const oldLayer = parentElement.__lifepilotRouteMapLayer;
    if (oldLayer) oldLayer.remove();
    const group = L.featureGroup();
    const markerSvg = `<svg xmlns="http://www.w3.org/2000/svg" width="30" height="40" viewBox="0 0 30 40"><path d="M15 1C7 1 1 7 1 15c0 10 14 24 14 24s14-14 14-24C29 7 23 1 15 1z" fill="#ff7b80" stroke="#fff" stroke-width="2"/><circle cx="15" cy="15" r="5" fill="#fff"/></svg>`;
    const icon = L.icon({iconUrl:`data:image/svg+xml,${encodeURIComponent(markerSvg)}`,
      iconSize:[30,40], iconAnchor:[15,40]});
    const origin = data.origin, destination = data.destination;
    L.marker([origin.latitude, origin.longitude], {icon}).bindPopup(`Origin: ${safeText(origin.label)}`).addTo(group);
    L.marker([destination.latitude, destination.longitude], {icon}).bindPopup(`Destination: ${safeText(destination.label)}`).addTo(group);
    const boundsPoints = [[origin.latitude, origin.longitude],[destination.latitude,destination.longitude]];
    for (const route of data.routes) {
      const line = L.polyline(route.points, {color:route.color,
        weight:route.selected?8:5, opacity:route.selected?1:.58});
      line.bindPopup(`${safeText(route.label)} · ${route.duration_minutes} min · ${route.distance_kilometers.toFixed(2)} km`);
      line.on("click", () => setTriggerValue("selected_route", route.label));
      line.addTo(group); route.points.forEach(point => boundsPoints.push(point));
    }
    group.addTo(map); parentElement.__lifepilotRouteMapLayer = group;
    if (boundsPoints.length) map.fitBounds(L.latLngBounds(boundsPoints), {padding:[24,24], maxZoom:14});
    const control = L.control({position:"topright"});
    control.onAdd = () => {
      const box = L.DomUtil.create("div","lifepilot-map-legend");
      box.innerHTML = "<strong>Route options</strong>";
      data.routes.forEach(route => {
        const button = document.createElement("button");
        button.type = "button"; button.dataset.route = route.label;
        button.style.fontWeight = route.selected ? "700" : "400";
        const swatch = document.createElement("span");
        swatch.style.color = route.color; swatch.textContent = "━ ";
        button.appendChild(swatch);
        button.appendChild(document.createTextNode(
          `${route.label} · ${route.duration_minutes} min · ${route.distance_kilometers.toFixed(2)} km`
        ));
        box.appendChild(button);
      });
      L.DomEvent.disableClickPropagation(box);
      box.querySelectorAll("button[data-route]").forEach(button => button.addEventListener("click", () => setTriggerValue("selected_route", button.dataset.route)));
      return box;
    };
    control.addTo(map);
    const oldControl = parentElement.__lifepilotRouteMapControl;
    if (oldControl) oldControl.remove();
    parentElement.__lifepilotRouteMapControl = control;
    status.textContent = data.unavailable_route_labels.length
      ? `Actual TomTom route geometry shown. Geometry unavailable for: ${data.unavailable_route_labels.join(", ")}.`
      : "Actual TomTom route geometry shown. Click a route or its legend entry to select it.";
    requestAnimationFrame(() => map.invalidateSize({pan:false}));
  }).catch(() => { status.textContent = "The route map could not load. Route details remain available below."; });
}
"""

_COMPONENT = st.components.v2.component(
    name="lifepilot_route_map", html=_HTML, css=_CSS, js=_JS
)


def render_route_map(payload: dict, *, key: str):
    """Render the route geometry map and return a route label clicked by the user."""
    return _COMPONENT(
        data=payload,
        on_selected_route_change=lambda: None,
        key=key,
        width="stretch",
        height=430,
    )
