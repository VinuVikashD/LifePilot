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

## Authentication troubleshooting and alert triggers

The sender reads `WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, and
`WHATSAPP_API_VERSION` from the project-root `.env`. A token being present only
confirms configuration; it does not prove that Meta still considers it valid or
that it has `whatsapp_business_messaging` permission. On a failed user-triggered
test, LifePilot now displays Meta's numeric error code/subcode and a bounded,
sanitized provider message when the response supplies them. For Graph error
code `190`, Meta documents an expired or invalid access token; subcodes `463`
and `467` indicate an expired/invalid session. Code `10` or permission codes
indicate a missing/revoked permission. Generate or refresh the token in Meta's
developer/business tools and ensure it belongs to the configured WhatsApp app
and has the required messaging permission. Do not paste tokens into issue
reports.

For a durable server-side credential, create or select a **System User** in Meta
Business Settings, assign it the WhatsApp Business Account/phone-number asset,
and issue a System User token for the app with the `whatsapp_business_messaging`
permission. Put that token in the project-root `.env` as
`WHATSAPP_ACCESS_TOKEN` (or provide it through the process environment). Keep it
private; LifePilot never prints it and does not refresh or replace tokens.

`config.load_settings()` resolves `.env` from the project root and calls
`load_dotenv(..., override=False)`: a value already in the process environment
takes precedence over `.env`. Because dotenv-loaded values live in the running
process environment, editing `.env` and refreshing the browser is insufficient.
Stop Streamlit completely and restart it from the project directory to reload a
changed token. Do not paste credentials into the UI or a terminal command that
will be saved in shell history.

The configured deployment was inspected locally without displaying credential
values: it selects `route_monitoring_update`, language `en`, with one body text
parameter (`WHATSAPP_TEMPLATE_HAS_BODY_PARAMETER=true`). This is the value LifePilot
uses; confirm in WhatsApp Manager that the approved template's locale is exactly
`en` and its body has exactly one `{{1}}` placeholder. The local application
cannot independently verify template approval or locale against Meta without a
separate template-management request.

### Offline notification dry-run

To preview the alert format and verify consent, preferences, deduplication, and
the configured 60-minute cooldown without making any HTTP request, run:

```powershell
.venv\Scripts\python.exe -m lifepilot.routing.whatsapp_dry_run
```

The workflow requires the configured `route_monitoring_update` template with one
text body parameter. It uses a temporary SQLite database, a capture-only sender,
and simulated route/departure values. The JSON report is written to the system
temporary directory and its path is printed. It contains synthetic alert text
and template metadata, not credentials or recipients. To choose a report path,
pass `--output <new-file.json>`; the command refuses to overwrite an existing
file. This is a dry-run report, not a WhatsApp delivery receipt.

WhatsApp alerts are generated for a configured significant route-duration
increase, a materially changed appointment departure recommendation or lost
arrival feasibility, a newly meaningful faster alternative, and worsening
forecast evidence for a future appointment. They respect global consent, verified
recipient, category preferences, appointment preference, persisted deduplication,
and the saved cooldown. Routine or failed checks do not send alerts. Alerts use
the approved template's single text parameter; no route addresses or coordinates
are included.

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
route sharing is a separate user-initiated action and does not use the automatic-alert cooldown.

No real WhatsApp message or live provider request is made by the test suite.

## Manual simulated test alerts

The Route Monitoring page includes a separate **WhatsApp Test Alerts** section
with three fixed scenarios: traffic congestion increase, a faster alternative,
and an earlier departure recommendation. Each preview begins with
**SIMULATED TEST ALERT** and states that its example values are not live route or
weather data.

This is an explicit, manual send through the existing Meta Cloud API sender. It
does not call TomTom or Open-Meteo, create or change monitoring jobs, write
production route records, or consume the automatic-alert cooldown. To use it:

1. Configure the existing approved template as
   `WHATSAPP_ALERT_TEMPLATE_NAME=route_monitoring_update`,
   `WHATSAPP_TEMPLATE_LANGUAGE=en`, and
   `WHATSAPP_TEMPLATE_HAS_BODY_PARAMETER=true` (one text parameter).
2. In Route Monitoring → WhatsApp alert settings, save your recipient, enable
   alerts, and explicitly opt in. The test-alert panel shows only a masked
   recipient.
3. Choose a scenario and review its preview. Click **Send Test Alert** to open
   the separate confirmation step.
4. Review the masked recipient and the exact pending message. Select the
   confirmation checkbox and click **Confirm and send one message**. This sends
   exactly one real WhatsApp message. **Cancel test alert** sends nothing.

Meta supplies the approved template's static wording. LifePilot places only the
scenario-specific `SIMULATED TEST ALERT` route update in its single `{{1}}` text
parameter; it does not repeat the template's static sentences inside the
parameter.

## Send a selected route to your verified WhatsApp number

The Route Monitoring page can send the currently selected TomTom primary or
alternative route to the same **saved and verified** recipient used by alert
settings. This manual action does not call TomTom, modify monitoring jobs, or
consume automatic-alert cooldowns. LifePilot displays the exact message and
masked recipient first. **Send selected route to my WhatsApp** opens a separate
confirmation step; it sends only after the user checks consent and clicks
**Confirm and send selected route**. Changing the selected route or saved
recipient settings invalidates the pending confirmation.

Route sharing reuses the existing approved `route_monitoring_update` Utility
template, configured with language `en` and one text body parameter. The full
message preview reflects the template's existing body:

```text
Your LifePilot route monitoring service has detected an update.

Route update: {{1}}

Please open LifePilot to review the latest monitoring results.
```

The existing `WHATSAPP_ALERT_TEMPLATE_NAME`, `WHATSAPP_TEMPLATE_LANGUAGE`, and
`WHATSAPP_TEMPLATE_HAS_BODY_PARAMETER` settings must match this template
contract. No new template settings or recipient are needed. The route summary
alone is sent as `{{1}}`; the template's static sentences are not duplicated in
the parameter. The same token, Phone Number ID, API version, and saved verified
recipient used by automatic alerts are reused. Meta acceptance means API
acceptance, not confirmed handset delivery.

The confirmation is consumed before the request, preventing a rerun or double
click from reusing it. Meta errors are shown as safe categories/status details;
credentials are never included. A successful response means Meta accepted the
request, not that the handset received it. Do not click the confirmation unless
you intend to send a real message. Automated tests use mocked senders and never
contact Meta.
