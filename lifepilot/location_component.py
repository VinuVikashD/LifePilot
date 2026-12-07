"""Small browser geolocation control for the Streamlit travel form.

Coordinates stay in the mounted component's browser memory after an explicit click.
The component sends them to Python only when the user submits a route request.
"""

import streamlit as st


_HTML = """
<div class="location-picker">
  <button id="detect-location" type="button">Detect my current location</button>
  <p id="location-status" role="status" aria-live="polite">
    Your browser location will only be requested after you click the button.
  </p>
  <div id="location-confirmation" hidden>
    <p id="location-coordinates"></p>
    <label>
      <input id="confirm-location" type="checkbox" />
      I confirm these coordinates are my starting location.
    </label>
    <p id="route-hint" hidden></p>
    <button id="create-plan" type="button" disabled>Create my plan</button>
  </div>
</div>
"""

_CSS = """
.location-picker { font: inherit; color: var(--st-text-color); }
.location-picker button {
  border: 0; border-radius: .5rem; padding: .55rem .9rem;
  background: var(--st-primary-color); color: white; cursor: pointer;
}
.location-picker button:disabled { opacity: .55; cursor: not-allowed; }
.location-picker p { margin: .45rem 0; }
.location-picker label { display: flex; align-items: center; gap: .5rem; }
"""

_JS = r"""
export default function ({ parentElement, data, setTriggerValue }) {
  const detectButton = parentElement.querySelector("#detect-location");
  const status = parentElement.querySelector("#location-status");
  const confirmation = parentElement.querySelector("#location-confirmation");
  const coordinateText = parentElement.querySelector("#location-coordinates");
  const confirmCheckbox = parentElement.querySelector("#confirm-location");
  const createButton = parentElement.querySelector("#create-plan");
  const routeHint = parentElement.querySelector("#route-hint");
  const routeEnabled = Boolean(data?.route_enabled);
  let coordinates = parentElement.__lifepilotCoordinates || null;

  function updateConfirmation() {
    const ready = Boolean(coordinates);
    confirmation.hidden = !ready;
    if (ready) {
      coordinateText.textContent =
        `Detected current location: ${coordinates.latitude.toFixed(6)}, ${coordinates.longitude.toFixed(6)}`;
    }
    createButton.disabled = !ready || !confirmCheckbox.checked || !routeEnabled;
    routeHint.hidden = routeEnabled;
    routeHint.textContent = routeEnabled
      ? ""
      : "Complete the destination and arrival or departure details before requesting a route.";
  }

  if (coordinates) status.textContent = "Location detected. Confirm it below before creating a plan.";
  updateConfirmation();

  detectButton.onclick = () => {
    if (!navigator.geolocation) {
      status.textContent = "Location is unavailable because this browser does not support geolocation.";
      return;
    }
    detectButton.disabled = true;
    status.textContent = "Detecting your location… Please respond to the browser permission prompt.";
    navigator.geolocation.getCurrentPosition(
      (position) => {
        coordinates = {
          latitude: position.coords.latitude,
          longitude: position.coords.longitude,
        };
        parentElement.__lifepilotCoordinates = coordinates;
        status.textContent = "Location detected. Confirm the coordinates below before creating a plan.";
        detectButton.disabled = false;
        updateConfirmation();
      },
      (error) => {
        if (error.code === 1) {
          status.textContent = "Location permission was denied. Allow location access in your browser or enter a location manually.";
        } else if (error.code === 3) {
          status.textContent = "Location detection timed out. Try again or enter a location manually.";
        } else {
          status.textContent = "Your current location is unavailable. Check your device location settings or enter it manually.";
        }
        detectButton.disabled = false;
      },
      { enableHighAccuracy: false, timeout: 15000, maximumAge: 0 },
    );
  };

  confirmCheckbox.onchange = updateConfirmation;
  createButton.onclick = () => {
    if (!coordinates || !confirmCheckbox.checked || !routeEnabled) return;
    setTriggerValue("route_request", coordinates);
  };
}
"""


_CURRENT_LOCATION_COMPONENT = st.components.v2.component(
    name="lifepilot_current_location_picker",
    html=_HTML,
    css=_CSS,
    js=_JS,
)


def render_current_location_picker(*, route_enabled: bool, key: str):
    """Render the click-to-detect control and return coordinates on route submit."""
    return _CURRENT_LOCATION_COMPONENT(
        data={"route_enabled": route_enabled},
        on_route_request_change=lambda: None,
        key=key,
        width="stretch",
        height=205,
    )
