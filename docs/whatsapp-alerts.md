# WhatsApp alerts and route map

## Route map

Route Monitoring uses the project's existing Leaflet custom component and
OpenStreetMap tiles. TomTom Calculate Route is requested with
`routeRepresentation=polyline`; the map draws the returned route points for the
primary route and each alternative. It does not substitute a straight line when
geometry is missing. Click a colored route or its legend entry to select that
route; the selector and existing Google Maps / WhatsApp sharing summary follow
the same selection. OpenStreetMap tiles require a browser internet connection.

## Meta WhatsApp Cloud API setup

LifePilot sends only approved template messages through Meta's Graph API. This
is required for business-initiated messages outside WhatsApp's customer-service
window. The send operation uses the phone-number ID and a Bearer access token;
the WhatsApp Business Account ID is not required by the message endpoint. Meta's
WhatsApp Cloud API collection documents the send-message endpoint and its
authorization pattern: [Meta WhatsApp Cloud API collection](https://www.postman.com/meta/whatsapp-business-platform/documentation/wlk6lh4/whatsapp-cloud-api).

1. In Meta for Developers, create/configure a business app and add the WhatsApp
   product. Connect a WhatsApp Business Account and a registered sending phone.
2. Obtain a server-side access token with the WhatsApp messaging permission and
   copy the sending **Phone Number ID**. Do not put the token in Streamlit code.
3. For dynamic LifePilot alerts, in WhatsApp Manager create and obtain approval
   for a Utility message template whose body contains exactly one text parameter, for example:
   `LifePilot alert: {{1}}`. Use the approved template name and language code.
   LifePilot passes the full concise alert as that parameter. The template must
   conform to Meta's current template and user opt-in policies.
   The sender also supports parameterless templates. For a Meta test-template
   request, set `WHATSAPP_TEMPLATE_HAS_BODY_PARAMETER=false`; the message's
   configured template then sends only its fixed body text, so use this mode for
   testing rather than dynamic weather/traffic alerts.
   For Meta's standard test template, configure
   `WHATSAPP_ALERT_TEMPLATE_NAME=hello_world`,
   `WHATSAPP_TEMPLATE_LANGUAGE=en_US`, and
   `WHATSAPP_TEMPLATE_HAS_BODY_PARAMETER=false`.
4. Copy `.env.example` to `.env` and set `WHATSAPP_ACCESS_TOKEN`,
   `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_API_VERSION`,
   `WHATSAPP_ALERT_TEMPLATE_NAME`, and optionally
   `WHATSAPP_TEMPLATE_LANGUAGE`. Set
   `WHATSAPP_TEMPLATE_HAS_BODY_PARAMETER=true` for a one-placeholder alert
   template, or `false` for a parameterless test template. Set
   `WHATSAPP_RECIPIENT_NUMBER` only if you
   want it prefilled. `WHATSAPP_BUSINESS_ACCOUNT_ID` is optional for sending.
   Choose a Graph API version currently supported by Meta. Never commit `.env`.
5. Open **Route Monitoring → WhatsApp alert settings**, enter your number in
   international format (for example `+919876543210`), select alert types, and
   explicitly opt in. Save settings. Automatic alerts remain disabled until you
   confirm receipt of a test message for this number.
6. Use **Send a test WhatsApp notification** only when you explicitly want to
   send a real test message. Meta may restrict test apps to recipients added and
   verified in the app dashboard. After you receive it, check the receipt
   confirmation and save the settings. Changing the saved number clears this
   confirmation.
7. Create a confirmed future appointment monitoring job with its existing
   explicit monitoring consent. Weather and traffic alerts are sent only when
   saved WhatsApp consent and category settings allow them.

Rain, precipitation, wind, visibility, departure-shift, route-duration, and
WhatsApp cooldown cutoffs are controlled by the existing or new
`FUTURE_TRAVEL_*`, `TRAFFIC_*`, and `WHATSAPP_ALERT_COOLDOWN_MINUTES` settings in
`.env.example`.

The dashboard marks an event `SENT` only when Meta's send endpoint returns a
message ID. That establishes API acceptance, not final handset delivery. Errors
are stored as safe categories such as `authentication_failed` or `rate_limited`;
tokens, full request URLs, message contents, recipient numbers, addresses, and
coordinates are not logged. The local SQLite database stores the user's
recipient number and consent settings; keep the project folder private.

Automatic checks run in the in-app scheduler and therefore run only while the
Streamlit process is open. Closing the app stops future checks and WhatsApp
alerts. The existing scheduler interval and job cadence are unchanged. The
manual **Share Route on WhatsApp** link remains user-initiated and separate from
these automatic alerts.

No real WhatsApp message or live provider request is made by the test suite.
