/**
 * Kent Denver Sports Email Automation
 *
 * Google Apps Script owns the sports email cron flow:
 * 0. Daily at midnight MT: refresh the public signage snapshot in the web app.
 * 1. Sunday 8:00 AM MT: create or confirm the weekly draft in the web app.
 * 2. Email the admin/ops list a review link to /emails?week=<YYYY-MM-DD>.
 * 3. Daily 1:00 PM MT: remind the admin/ops list if today's scheduled week is still unapproved.
 * 4. Daily 4:00 PM MT: dispatch only the approved payloads scheduled for that day, and tell the
 *    admin/ops list when a scheduled week was skipped because nobody approved it.
 *
 * Required Script Properties:
 * - API_BASE_URL
 * - AUTOMATION_API_KEY
 *
 * Cloud Run-owned settings fetched from `/api/emails/automation/settings`:
 * - admin notification emails
 * - middle-school / upper-school recipient lists
 * - sender display name, reply-to email, and timezone
 *
 * Optional Script Properties:
 * - none
 */

const CONFIG = {
  API_ACTOR: 'google-apps-script',
  EMAIL_FROM_NAME: 'Student Leadership',
  REPLY_TO_EMAIL: 'studentleader@kentdenver.org',
  TIMEZONE: 'America/Denver'
};

const MANAGED_TRIGGER_FUNCTIONS = ['refreshDailySignage', 'runSundayDraftCycle', 'sendApprovalReminder', 'sendSportsEmails'];
let EFFECTIVE_CONFIG_CACHE = null;

function getScriptProperties() {
  return PropertiesService.getScriptProperties();
}

function getRawProperty(name) {
  return String(getScriptProperties().getProperty(name) || '').trim();
}

function getRequiredProperty(name) {
  const value = getRawProperty(name);
  if (!value) {
    throw new Error(`Missing required Script Property: ${name}`);
  }
  return value;
}

function parseEmailList(value) {
  return String(value || '')
    .split(/[,\n;]/)
    .map(item => item.trim())
    .filter(Boolean);
}

function getBaseScriptConfig() {
  return {
    API_BASE_URL: getRequiredProperty('API_BASE_URL').replace(/\/+$/, ''),
    API_ACTOR: CONFIG.API_ACTOR,
    AUTOMATION_API_KEY: getRequiredProperty('AUTOMATION_API_KEY')
  };
}

function fetchAutomationSettings(config) {
  const url = `${config.API_BASE_URL}/api/emails/automation/settings`;
  return fetchJson(url, { method: 'GET' }, config);
}

function getEffectiveConfig() {
  if (EFFECTIVE_CONFIG_CACHE) {
    return EFFECTIVE_CONFIG_CACHE;
  }

  const baseConfig = getBaseScriptConfig();
  const payload = fetchAutomationSettings(baseConfig);
  const remoteConfig = payload && payload.config && typeof payload.config === 'object' ? payload.config : {};
  const adminNotificationEmails = parseEmailList(remoteConfig.admin_notification_emails);
  const recipients = remoteConfig.email_recipients && typeof remoteConfig.email_recipients === 'object'
    ? remoteConfig.email_recipients
    : {};
  const middleSchool = recipients.middle_school && typeof recipients.middle_school === 'object'
    ? recipients.middle_school
    : {};
  const upperSchool = recipients.upper_school && typeof recipients.upper_school === 'object'
    ? recipients.upper_school
    : {};

  EFFECTIVE_CONFIG_CACHE = {
    API_BASE_URL: baseConfig.API_BASE_URL,
    API_ACTOR: baseConfig.API_ACTOR,
    AUTOMATION_API_KEY: baseConfig.AUTOMATION_API_KEY,
    ADMIN_NOTIFICATION_EMAILS: adminNotificationEmails,
    EMAIL_FROM_NAME: String(remoteConfig.email_from_name || CONFIG.EMAIL_FROM_NAME).trim() || CONFIG.EMAIL_FROM_NAME,
    REPLY_TO_EMAIL: String(remoteConfig.reply_to_email || CONFIG.REPLY_TO_EMAIL).trim() || CONFIG.REPLY_TO_EMAIL,
    TIMEZONE: String(remoteConfig.timezone || CONFIG.TIMEZONE).trim() || CONFIG.TIMEZONE,
    EMAIL_RECIPIENTS: {
      MIDDLE_SCHOOL: {
        to: String(middleSchool.to || '').trim(),
        bcc: parseEmailList(middleSchool.bcc)
      },
      UPPER_SCHOOL: {
        to: String(upperSchool.to || '').trim(),
        bcc: parseEmailList(upperSchool.bcc)
      }
    }
  };

  return EFFECTIVE_CONFIG_CACHE;
}

function validateConfiguration(options) {
  let config;
  let errorMessage = '';
  try {
    config = getEffectiveConfig();
  } catch (error) {
    errorMessage = String(error && error.message || '');
    const missingMatch = errorMessage.match(/Missing required Script Property: (.+)$/);
    return {
      ok: false,
      missing: missingMatch ? [missingMatch[1]] : ['unknown'],
      error: errorMessage,
      config: {
        API_BASE_URL: getRawProperty('API_BASE_URL'),
        ADMIN_NOTIFICATION_EMAILS: [],
        EMAIL_RECIPIENTS: {
          MIDDLE_SCHOOL: { to: '', bcc: [] },
          UPPER_SCHOOL: { to: '', bcc: [] }
        }
      }
    };
  }
  const missing = [];

  if (!config.API_BASE_URL) missing.push('API_BASE_URL');
  if (!config.AUTOMATION_API_KEY) missing.push('AUTOMATION_API_KEY');
  if (!config.ADMIN_NOTIFICATION_EMAILS.length) missing.push('ADMIN_NOTIFICATION_EMAILS');
  if (!(options && options.skipRecipients)) {
    if (!config.EMAIL_RECIPIENTS.MIDDLE_SCHOOL.to) missing.push('MIDDLE_SCHOOL_TO');
    if (!config.EMAIL_RECIPIENTS.UPPER_SCHOOL.to) missing.push('UPPER_SCHOOL_TO');
  }

  return {
    ok: missing.length === 0,
    missing,
    config
  };
}

function assertConfigured(options) {
  const result = validateConfiguration(options);
  if (!result.ok) {
    if (result.error) {
      throw new Error(result.error);
    }
    throw new Error(`Missing required Script Properties: ${result.missing.join(', ')}`);
  }
  return result.config;
}

function runSundayDraftCycle() {
  const config = assertConfigured({ skipRecipients: true });
  const weekId = getCurrentWeekId();

  try {
    console.log(`📥 Starting Sunday draft cycle for ${weekId}...`);
    const ingestResult = triggerScheduledIngest(weekId, config);
    if (shouldSuppressReviewNotification(ingestResult)) {
      const message = `Suppressed review notification for ${weekId} because the week is marked “No email this week”.`;
      reportAutomationActivity(
        weekId,
        'review_notification',
        'suppressed',
        message,
        { reason: 'week_marked_skip', delivery: ingestResult.week.delivery }
      );
      logEmailActivity('SKIP', message);
      return;
    }
    sendAdminReviewNotification(weekId, ingestResult, config);
    reportAutomationActivity(
      weekId,
      'review_notification',
      'success',
      `Sent review notification for ${weekId}`,
      { recipients: config.ADMIN_NOTIFICATION_EMAILS, ingest_action: ingestResult.action }
    );
    logEmailActivity('DRAFT', `Weekly draft cycle ${ingestResult.action} for ${weekId}`);
  } catch (error) {
    console.error('❌ Error in runSundayDraftCycle:', error);
    try {
      sendErrorNotification(`Error running Sunday draft cycle for ${weekId}: ${error.message}`, config);
      reportAutomationActivity(
        weekId,
        'review_notification',
        'failed',
        `Sunday draft cycle failed for ${weekId}: ${error.message}`
      );
    } catch (notificationError) {
      console.error('❌ Error while notifying ops about Sunday draft cycle failure:', notificationError);
    }
    logEmailActivity('ERROR', `Draft cycle failed for ${weekId}: ${error.message}`);
  }
}

function runSundayDraftCycleManual() {
  runSundayDraftCycle();
}

function refreshDailySignage() {
  const config = assertConfigured({ skipRecipients: true });
  const dayId = getCurrentSignageDayId();

  try {
    console.log(`🖥️ Refreshing signage snapshot for ${dayId}...`);
    const refreshResult = triggerSignageRefresh(dayId, config);
    console.log(`✅ Signage refresh ${refreshResult.action || 'completed'} for ${dayId}`);
    logEmailActivity('SIGNAGE', `Daily signage refresh ${refreshResult.action || 'completed'} for ${dayId}`);
  } catch (error) {
    console.error('❌ Error in refreshDailySignage:', error);
    sendErrorNotification(`Error refreshing digital signage for ${dayId}: ${error.message}`, config);
    logEmailActivity('ERROR', `Daily signage refresh failed for ${dayId}: ${error.message}`);
  }
}

function refreshDailySignageManual() {
  refreshDailySignage();
}

function sendSportsEmails() {
  const config = assertConfigured();
  const dispatch = resolveSendDispatch(config);
  dispatchSportsEmails(dispatch, config, {
    label: 'automated',
    notifyOnError: true,
    throwOnError: false
  });
}

function sendSportsEmailsManual() {
  sendSportsEmails();
}

function sendSportsEmailsManualForWeek(weekId) {
  const config = assertConfigured();
  return dispatchSportsEmails(resolveManualSendDispatch(weekId, config), config, {
    label: 'manual',
    notifyOnError: true,
    throwOnError: true
  });
}

function dispatchSportsEmails(dispatch, config, options) {
  let weekId = 'unknown';
  let sendClaimed = false;
  const label = options && options.label ? options.label : 'automated';
  const notifyOnError = !options || options.notifyOnError !== false;
  const throwOnError = Boolean(options && options.throwOnError);

  try {
    if (!dispatch.shouldAttempt) {
      console.log(`⏭️ No scheduled send window today (${dispatch.todayIso || 'unknown day'}).`);
      logEmailActivity('SKIP', `No scheduled send window today (${dispatch.dayType})`);
      return { ok: false, status: 'skipped', week_id: weekId, message: `No scheduled send window today (${dispatch.dayType})` };
    }
    weekId = dispatch.weekId;

    console.log(`🏈 Starting ${label} sports email sending...`);
    console.log(`📅 Evaluating ${label} delivery for week: ${weekId}`);

    const payload = fetchApprovedEmailPayloads(weekId, config);
    const readiness = evaluatePayloadForDispatch(payload, dispatch);
    if (!readiness.shouldSend) {
      console.log(`⏭️ ${readiness.message}`);
      reportAutomationActivity(weekId, 'send', 'skipped', readiness.message, { delivery: payload.delivery || {}, approved: !!payload.approved });
      logEmailActivity('SKIP', readiness.message);
      if (readiness.awaitingApproval && dispatch.requiredMode !== 'manual' && hasEventsToSend(payload)) {
        sendApprovalNotice(weekId, 'missed', config);
      }
      return { ok: false, status: 'skipped', week_id: weekId, message: readiness.message };
    }

    if (!ensureWeekCanSend(payload.sent, weekId)) {
      reportAutomationActivity(weekId, 'send', 'skipped', `Week ${weekId} already marked sent; no delivery attempted.`);
      return { ok: false, status: 'skipped', week_id: weekId, message: `Week ${weekId} already marked sent; no delivery attempted.` };
    }

    const emails = normalizeApprovedOutputs(payload, weekId);

    const audiencesToSend = [
      { key: 'middle-school', recipients: config.EMAIL_RECIPIENTS.MIDDLE_SCHOOL, email: emails.middleSchool },
      { key: 'upper-school', recipients: config.EMAIL_RECIPIENTS.UPPER_SCHOOL, email: emails.upperSchool },
    ].filter(a => {
      if (!a.email) return true; // guard: absent email output falls through to be caught during send
      const count = a.email.rendered_occurrence_count;
      return typeof count !== 'number' || count > 0; // absent/non-numeric → include (don't suppress silently)
    });

    if (audiencesToSend.length === 0) {
      console.log(`⏭️ No events for any audience in week ${weekId}; skipping email delivery.`);
      reportAutomationActivity(weekId, 'send', 'skipped', `No events for any audience in week ${weekId}; no emails sent.`, {
        delivery: payload.delivery || {},
        approved: !!payload.approved,
        audience_counts: {
          'middle-school': typeof emails.middleSchool.rendered_occurrence_count === 'number' ? emails.middleSchool.rendered_occurrence_count : null,
          'upper-school': typeof emails.upperSchool.rendered_occurrence_count === 'number' ? emails.upperSchool.rendered_occurrence_count : null,
        }
      });
      logEmailActivity('SKIP', `No events in either audience for week ${weekId}`);
      return { ok: false, status: 'skipped', week_id: weekId, message: `No events for any audience in week ${weekId}; no emails sent.` };
    }

    const sendClaim = claimWeekSend(weekId, config);

    if (sendClaim && sendClaim.sent) {
      console.warn(`⚠️ Week ${weekId} was marked sent before this run could claim it.`);
      logEmailActivity('SKIP', `Week ${weekId} already marked sent before send claim`);
      return;
    }
    if (!sendClaim || !sendClaim.sending) {
      throw new Error(`Failed to claim week ${weekId} for sending before email delivery`);
    }

    sendClaimed = true;

    let sentCount = 0;
    for (const { key, recipients, email } of audiencesToSend) {
      if (!sendEmail(recipients, email.subject, email.html, config)) {
        throw new Error(`Failed to send ${key} email for ${weekId}`);
      }
      sentCount++;
    }

    const sentState = markWeekSent(weekId, config);

    console.log(`✅ Successfully sent ${sentCount} approved sports emails for week ${weekId}!`);
    console.log(`📝 Backend sent-state recorded: ${JSON.stringify(sentState)}`);
    reportAutomationActivity(weekId, 'send', 'success', `Delivered ${sentCount} audience emails for ${weekId}`);
    logEmailActivity('SUCCESS', `Sent ${sentCount} emails for week ${weekId}`);
    return { ok: true, status: 'sent', week_id: weekId, sent_count: sentCount, sent: sentState };
  } catch (error) {
    console.error('❌ Error in sendSportsEmails:', error);
    const errorMessage = sendClaimed
      ? `Error sending sports emails: ${error.message}\n\nWeek ${weekId} remains claimed as sending to prevent duplicate reruns. Verify whether any audience emails were delivered before resolving the backend sent-state.`
      : `Error sending sports emails: ${error.message}`;
    if (notifyOnError) {
      sendErrorNotification(errorMessage, config);
    }
    reportAutomationActivity(weekId, 'send', 'failed', errorMessage);
    logEmailActivity('ERROR', errorMessage);
    if (throwOnError) {
      throw new Error(errorMessage);
    }
    return { ok: false, status: 'failed', week_id: weekId, message: errorMessage };
  }
}

function doPost(e) {
  try {
    const payload = parseJsonPostPayload(e);
    if (payload.action === 'ping') {
      const suppliedKey = String(payload.automation_key || '').trim();
      if (!suppliedKey || suppliedKey !== getRequiredProperty('AUTOMATION_API_KEY')) {
        return jsonResponse({ ok: false, error: 'Invalid automation key' });
      }
      return jsonResponse({
        ok: true,
        status: 'pong',
        service: 'sports-email-sender',
        actor: String(payload.actor || 'unknown').trim() || 'unknown'
      });
    }
    if (payload.action !== 'send_sports_email') {
      return jsonResponse({ ok: false, error: 'Unsupported action' });
    }
    const suppliedKey = String(payload.automation_key || '').trim();
    if (!suppliedKey || suppliedKey !== getRequiredProperty('AUTOMATION_API_KEY')) {
      return jsonResponse({ ok: false, error: 'Invalid automation key' });
    }
    const weekId = String(payload.week_id || '').trim();
    if (!/^\d{4}-\d{2}-\d{2}$/.test(weekId)) {
      return jsonResponse({ ok: false, error: 'week_id must use YYYY-MM-DD format' });
    }
    const result = sendSportsEmailsManualForWeek(weekId);
    return jsonResponse(result);
  } catch (error) {
    return jsonResponse({ ok: false, error: String(error && error.message || error) });
  }
}

function parseJsonPostPayload(e) {
  const contents = e && e.postData && e.postData.contents ? e.postData.contents : '{}';
  try {
    const payload = JSON.parse(contents);
    return payload && typeof payload === 'object' ? payload : {};
  } catch (error) {
    throw new Error('Request body must be valid JSON');
  }
}

function jsonResponse(payload) {
  return ContentService
    .createTextOutput(JSON.stringify(payload || {}))
    .setMimeType(ContentService.MimeType.JSON);
}

function getTargetMondayDate() {
  const timezone = getEffectiveConfig().TIMEZONE;
  const today = getTodayInTimezone(timezone);
  const isoWeekday = getIsoWeekdayInTimezone(today);

  let daysUntilMonday;
  if (isoWeekday === 7) {
    daysUntilMonday = 1;
  } else if (isoWeekday === 1) {
    daysUntilMonday = 0;
  } else {
    daysUntilMonday = 8 - isoWeekday;
  }

  return addDaysUtc(today, daysUntilMonday);
}

function getCurrentMondayDate() {
  const timezone = getEffectiveConfig().TIMEZONE;
  const today = getTodayInTimezone(timezone);
  const isoWeekday = getIsoWeekdayInTimezone(today);
  const daysSinceMonday = isoWeekday === 7 ? 6 : isoWeekday - 1;
  return addDaysUtc(today, -daysSinceMonday);
}

function getTodayIsoInTimezone(timezone) {
  return Utilities.formatDate(new Date(), timezone, 'yyyy-MM-dd');
}

function getTodayInTimezone(timezone) {
  return utcDateFromIso(getTodayIsoInTimezone(timezone));
}

function getIsoWeekdayInTimezone(date) {
  const day = date.getUTCDay();
  return day === 0 ? 7 : day;
}

function utcDateFromIso(isoDate) {
  const parts = String(isoDate || '').split('-').map(part => Number(part));
  return new Date(Date.UTC(parts[0], parts[1] - 1, parts[2]));
}

function addDaysUtc(date, days) {
  const next = new Date(date.getTime());
  next.setUTCDate(next.getUTCDate() + Number(days || 0));
  return next;
}

function getCurrentWeekId() {
  return formatUtcIsoDate(getTargetMondayDate());
}

function getCurrentWeekFolder() {
  return Utilities.formatDate(getTargetMondayDate(), 'UTC', 'MMMdd').toLowerCase();
}

function getCurrentMondayWeekId() {
  return formatUtcIsoDate(getCurrentMondayDate());
}

function getSundayBeforeWeekId(weekId) {
  return formatUtcIsoDate(addDaysUtc(utcDateFromIso(weekId), -1));
}

function normalizeDelivery(delivery, weekId) {
  const source = delivery && typeof delivery === 'object' ? delivery : {};
  const mode = String(source.mode || 'default').trim().toLowerCase();
  const normalizedMode = ['default', 'postpone', 'skip'].indexOf(mode) >= 0 ? mode : 'default';
  return {
    mode: normalizedMode,
    send_on: normalizedMode === 'skip'
      ? ''
      : String(source.send_on || (normalizedMode === 'default' ? getSundayBeforeWeekId(weekId) : weekId)).trim(),
    send_time: String(source.send_time || '16:00').trim() || '16:00',
  };
}

function resolveSendDispatch(config) {
  const today = getTodayInTimezone(config.TIMEZONE);
  const isoWeekday = getIsoWeekdayInTimezone(today);
  const todayIso = formatUtcIsoDate(today);

  if (isoWeekday === 7) {
    return {
      shouldAttempt: true,
      dayType: 'sunday',
      todayIso,
      weekId: getCurrentWeekId(),
      requiredMode: 'default',
    };
  }

  if (isoWeekday >= 1 && isoWeekday <= 4) {
    return {
      shouldAttempt: true,
      dayType: 'weekday',
      todayIso,
      weekId: getCurrentMondayWeekId(),
      requiredMode: 'postpone',
    };
  }

  return {
    shouldAttempt: false,
    dayType: 'off',
    todayIso,
    weekId: '',
    requiredMode: '',
  };
}

function resolveManualSendDispatch(weekId, config) {
  return {
    shouldAttempt: true,
    dayType: 'manual',
    todayIso: getTodayIsoInTimezone(config.TIMEZONE),
    weekId,
    requiredMode: 'manual',
  };
}

function formatUtcIsoDate(date) {
  return Utilities.formatDate(date, 'UTC', 'yyyy-MM-dd');
}

function evaluatePayloadForDispatch(payload, dispatch) {
  const delivery = normalizeDelivery(payload && payload.delivery, dispatch.weekId);

  if (delivery.mode === 'skip') {
    return { shouldSend: false, message: `Week ${dispatch.weekId} is marked “No email this week”; skipping delivery.` };
  }

  if (dispatch.requiredMode === 'default') {
    if (delivery.mode !== 'default') {
      return { shouldSend: false, message: `Week ${dispatch.weekId} is postponed; Sunday dispatcher is skipping it.` };
    }
    if (delivery.send_on && delivery.send_on !== dispatch.todayIso) {
      return { shouldSend: false, message: `Week ${dispatch.weekId} default send is scheduled for ${delivery.send_on}; not sending today.` };
    }
  }

  if (dispatch.requiredMode === 'postpone') {
    if (delivery.mode !== 'postpone') {
      return { shouldSend: false, message: `Week ${dispatch.weekId} is not scheduled for a weekday postponed send.` };
    }
    if (delivery.send_on !== dispatch.todayIso) {
      return { shouldSend: false, message: `Week ${dispatch.weekId} postponed send is scheduled for ${delivery.send_on}; not sending today.` };
    }
  }

  if (!payload || payload.approved !== true) {
    return { shouldSend: false, awaitingApproval: true, message: `Week ${dispatch.weekId} is not approved for sending yet.` };
  }

  return {
    shouldSend: true,
    message: dispatch.requiredMode === 'manual'
      ? `Week ${dispatch.weekId} is approved for manual send.`
      : `Week ${dispatch.weekId} is scheduled to send now.`
  };
}

function shouldSuppressReviewNotification(ingestResult) {
  return Boolean(
    ingestResult
    && ingestResult.action === 'skipped'
    && ingestResult.week
    && ingestResult.week.delivery
    && String(ingestResult.week.delivery.mode || '').trim().toLowerCase() === 'skip'
  );
}

function getCurrentSignageDayId() {
  return Utilities.formatDate(new Date(), getEffectiveConfig().TIMEZONE, 'yyyy-MM-dd');
}

function fetchApprovedEmailPayloads(weekId, config) {
  const url = `${config.API_BASE_URL}/api/emails/weeks/${encodeURIComponent(weekId)}/sender-output`;
  console.log(`📥 Fetching approved sender payloads from: ${url}`);
  return fetchJson(url, { method: 'GET' }, config);
}

function triggerScheduledIngest(weekId, config) {
  const url = `${config.API_BASE_URL}/api/emails/automation/weeks/${encodeURIComponent(weekId)}/scheduled-ingest`;
  console.log(`📥 Triggering scheduled ingest at: ${url}`);
  return fetchJson(url, { method: 'POST' }, config);
}

function triggerSignageRefresh(dayId, config) {
  const url = `${config.API_BASE_URL}/api/signage/automation/days/${encodeURIComponent(dayId)}/refresh`;
  console.log(`📥 Triggering signage refresh at: ${url}`);
  return fetchJson(url, { method: 'POST' }, config);
}

function pingBackend(config) {
  const url = `${config.API_BASE_URL}/api/emails/automation/ping`;
  console.log(`📥 Pinging backend automation API at: ${url}`);
  return fetchJson(url, { method: 'GET' }, config);
}

function reportAutomationActivity(weekId, eventType, status, message, details) {
  try {
    const config = assertConfigured({ skipRecipients: true });
    const url = `${config.API_BASE_URL}/api/emails/automation/weeks/${encodeURIComponent(weekId)}/activity`;
    fetchJson(url, {
      method: 'POST',
      payload: JSON.stringify({
        event_type: eventType,
        status,
        message,
        details: details || {}
      })
    }, config);
  } catch (error) {
    console.error(`Failed to record automation activity (${eventType}/${status}) for ${weekId}:`, error);
  }
}

function normalizeApprovedOutputs(payload, weekId) {
  if (!payload || payload.ok !== true || payload.approved !== true) {
    throw new Error(`Week ${weekId} is not approved for sending`);
  }

  const outputs = payload.outputs || {};
  const middleSchool = outputs['middle-school'];
  const upperSchool = outputs['upper-school'];

  if (!middleSchool || !middleSchool.subject || !middleSchool.html) {
    throw new Error(`Approved middle-school payload is missing for week ${weekId}`);
  }
  if (!upperSchool || !upperSchool.subject || !upperSchool.html) {
    throw new Error(`Approved upper-school payload is missing for week ${weekId}`);
  }

  return {
    middleSchool,
    upperSchool
  };
}

function ensureWeekCanSend(sentState, weekId) {
  if (sentState && sentState.sent) {
    console.warn(`⚠️ Week ${weekId} is already marked as sent by ${sentState.sent_by || 'unknown actor'} at ${sentState.sent_at || 'unknown time'}.`);
    logEmailActivity('SKIP', `Week ${weekId} already marked sent`);
    return false;
  }

  if (sentState && sentState.sending) {
    throw new Error(
      `Week ${weekId} is already claimed for sending by ${sentState.sending_by || 'unknown actor'} at ${sentState.sending_at || 'unknown time'}. ` +
      'Do not retry until the prior attempt is verified, or duplicate emails may be sent.'
    );
  }

  return true;
}

function fetchJson(url, options, config) {
  const requestOptions = Object.assign(
    {
      muteHttpExceptions: true,
      contentType: 'application/json; charset=UTF-8',
      headers: buildApiHeaders(config)
    },
    options || {}
  );

  const response = UrlFetchApp.fetch(url, requestOptions);
  const status = response.getResponseCode();
  const rawText = response.getContentText('UTF-8');

  let payload;
  try {
    payload = rawText ? JSON.parse(rawText) : {};
  } catch (error) {
    throw new Error(`API returned non-JSON response (${status})`);
  }

  if (status >= 200 && status < 300) {
    return payload;
  }

  const message = payload && payload.error ? payload.error : `API request failed with status ${status}`;
  throw new Error(message);
}

function buildApiHeaders(config) {
  return {
    'User-Agent': 'Kent Denver Sports Email Bot',
    'X-Email-Actor': config.API_ACTOR,
    'X-Automation-Key': config.AUTOMATION_API_KEY
  };
}

function getApiBaseUrl() {
  return assertConfigured({ skipRecipients: true }).API_BASE_URL;
}

function getReviewUrl(weekId) {
  return `${getApiBaseUrl()}/emails?week=${encodeURIComponent(weekId)}`;
}

function claimWeekSend(weekId, config) {
  return updateWeekSendState(weekId, 'sending', config);
}

function markWeekSent(weekId, config) {
  return updateWeekSendState(weekId, 'sent', config);
}

function updateWeekSendState(weekId, state, config) {
  const url = `${config.API_BASE_URL}/api/emails/weeks/${encodeURIComponent(weekId)}/sent`;
  const payload = fetchJson(url, {
    method: 'POST',
    payload: JSON.stringify({ week_id: weekId, state })
  }, config);
  return payload.sent || (payload.week && payload.week.sent) || null;
}

function sendEmail(recipientConfig, subject, htmlContent, config) {
  try {
    console.log(`📧 Sending email to: ${recipientConfig.to}`);
    if (recipientConfig.bcc && recipientConfig.bcc.length > 0) {
      console.log(`📧 BCC: ${recipientConfig.bcc.join(', ')}`);
    }

    const emailOptions = {
      to: recipientConfig.to,
      subject: subject,
      htmlBody: htmlContent,
      name: config.EMAIL_FROM_NAME,
      replyTo: config.REPLY_TO_EMAIL,
      charset: 'UTF-8',
      noReply: false
    };

    if (recipientConfig.bcc && recipientConfig.bcc.length > 0) {
      emailOptions.bcc = recipientConfig.bcc.join(',');
    }

    MailApp.sendEmail(emailOptions);

    console.log('✅ Email sent successfully');
    return true;
  } catch (error) {
    console.error('❌ Error sending email:', error);
    return false;
  }
}

const SOURCE_CHANGE_GROUPS = [
  ['added', 'New'],
  ['removed', 'No longer listed (hidden in the draft)'],
  ['restored', 'Back on the calendar'],
  ['status_changed', 'Status changed'],
  ['date_changed', 'Date changed'],
  ['time_changed', 'Time changed'],
  ['location_changed', 'Location changed']
];
const MAX_REVIEW_EMAIL_CHANGES = 30;

function escapeHtmlText(value) {
  return String(value == null ? '' : value)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

/**
 * Render the backend's source-refresh change list (ingestResult.changes) as text and HTML,
 * grouped by kind of change. Returns empty strings when the result carries no change list.
 */
function formatSourceChanges(changes) {
  const items = changes && Array.isArray(changes.items) ? changes.items : [];
  if (!changes || typeof changes !== 'object') {
    return { text: '', html: '' };
  }
  if (!items.length) {
    const line = 'No changes on the source calendars since the last refresh.';
    return { text: `${line}\n\n`, html: `<p>${line}</p>` };
  }

  let shown = 0;
  let text = 'Changes on the source calendars since the last refresh:\n';
  let html = '<p><strong>Changes on the source calendars since the last refresh</strong></p>';
  SOURCE_CHANGE_GROUPS.forEach(([type, heading]) => {
    const group = items.filter(item => item && item.type === type);
    if (!group.length || shown >= MAX_REVIEW_EMAIL_CHANGES) return;
    const visible = group.slice(0, MAX_REVIEW_EMAIL_CHANGES - shown);
    shown += visible.length;
    text += `\n${heading} (${group.length})\n` + visible.map(item => `- ${item.label}: ${item.detail}`).join('\n') + '\n';
    html += `<p style="margin:12px 0 4px 0;"><strong>${escapeHtmlText(heading)} (${group.length})</strong></p><ul style="margin:0;">` +
      visible.map(item => `<li>${escapeHtmlText(item.label)}: ${escapeHtmlText(item.detail)}</li>`).join('') +
      '</ul>';
  });
  if (items.length > shown) {
    const more = `…and ${items.length - shown} more in the review dashboard.`;
    text += `${more}\n`;
    html += `<p>${more}</p>`;
  }
  return { text: `${text}\n`, html };
}

function sendAdminReviewNotification(weekId, ingestResult, config) {
  const reviewUrl = getReviewUrl(weekId);
  const sourceSummary = ingestResult && ingestResult.source_summary ? ingestResult.source_summary : {};
  const totalEvents = Number(sourceSummary.total_events || 0);
  const athleticsEvents = Number(sourceSummary.athletics_events || 0);
  const artsEvents = Number(sourceSummary.arts_events || 0);
  const action = ingestResult && ingestResult.action;
  const created = action === 'created';
  const refreshed = action === 'refreshed';
  const changes = formatSourceChanges(ingestResult && ingestResult.changes);
  const changeTotal = Number(ingestResult && ingestResult.changes && ingestResult.changes.total || 0);
  let subject = `Review existing sports email draft for ${weekId}`;
  let statusLine = 'A weekly draft already existed for this week, so the backend left it unchanged.';
  let countsLine = 'Existing draft preserved. Open the review link to continue editing and approval.';
  if (created) {
    subject = `Review sports email draft for ${weekId}`;
    statusLine = `A new weekly draft is ready for review with ${totalEvents} imported events.`;
  } else if (refreshed) {
    subject = changeTotal
      ? `Review refreshed sports email draft for ${weekId} (${changeTotal} change${changeTotal === 1 ? '' : 's'})`
      : `Review refreshed sports email draft for ${weekId}`;
    statusLine = 'The weekly draft was refreshed from the source calendars. Your edits to imported events were kept.';
  }
  if (created || refreshed) {
    countsLine = `Imported events: ${athleticsEvents} athletics, ${artsEvents} arts, ${totalEvents} total.`;
  }

  MailApp.sendEmail({
    to: config.ADMIN_NOTIFICATION_EMAILS.join(','),
    subject,
    body:
      `${statusLine}\n\n` +
      `${countsLine}\n\n` +
      changes.text +
      `Review and approve here:\n${reviewUrl}\n`,
    htmlBody:
      `<p>${statusLine}</p>` +
      `<p>${countsLine}</p>` +
      changes.html +
      `<p><a href="${reviewUrl}">Open weekly review</a></p>`,
    name: config.EMAIL_FROM_NAME,
    replyTo: config.REPLY_TO_EMAIL,
    charset: 'UTF-8'
  });
}

function sendApprovalReminder() {
  const config = assertConfigured({ skipRecipients: true });
  const dispatch = resolveSendDispatch(config);
  if (!dispatch.shouldAttempt) {
    return;
  }

  try {
    const payload = fetchApprovedEmailPayloads(dispatch.weekId, config);
    const readiness = evaluatePayloadForDispatch(payload, dispatch);
    if (!readiness.awaitingApproval || !hasEventsToSend(payload)) {
      return;
    }
    sendApprovalNotice(dispatch.weekId, 'reminder', config);
  } catch (error) {
    // The 4 PM dispatch reports real failures; a missed reminder should not page anyone.
    console.error('❌ Error checking approval for reminder:', error);
    logEmailActivity('ERROR', `Approval reminder check failed for ${dispatch.weekId}: ${error.message}`);
  }
}

function hasEventsToSend(payload) {
  const counts = payload && payload.audience_event_counts;
  if (!counts || typeof counts !== 'object') {
    return true; // Older backends omit counts; assume there is something to send.
  }
  return Object.keys(counts).some(audience => Number(counts[audience]) > 0);
}

function sendApprovalNotice(weekId, kind, config) {
  const reviewUrl = getReviewUrl(weekId);
  const isReminder = kind === 'reminder';
  const subject = isReminder
    ? `Reminder: approve the weekly email for ${weekId} before 4 PM`
    : `Weekly email for ${weekId} was not sent: not approved`;
  const statusLine = isReminder
    ? `The weekly email for the week of ${weekId} is scheduled to go out today at 4 PM, but it has not been approved yet.`
    : `The weekly email for the week of ${weekId} was scheduled for today, but it was not approved, so nothing was sent.`;
  const actionLine = isReminder
    ? 'Review and approve it here:'
    : 'Approve it and use Send Now, or postpone it to a weekday:';

  try {
    MailApp.sendEmail({
      to: config.ADMIN_NOTIFICATION_EMAILS.join(','),
      subject,
      body: `${statusLine}\n\n${actionLine}\n${reviewUrl}\n`,
      htmlBody: `<p>${statusLine}</p><p>${actionLine} <a href="${reviewUrl}">Open weekly review</a></p>`,
      name: config.EMAIL_FROM_NAME,
      replyTo: config.REPLY_TO_EMAIL,
      charset: 'UTF-8'
    });
    reportAutomationActivity(weekId, isReminder ? 'approval_reminder' : 'missed_send_notice', 'success', subject, { recipients: config.ADMIN_NOTIFICATION_EMAILS });
  } catch (error) {
    console.error('❌ Error sending approval notice:', error);
    logEmailActivity('ERROR', `Approval ${kind} notice failed for ${weekId}: ${error.message}`);
  }
}

function sendErrorNotification(errorMessage, config) {
  try {
    MailApp.sendEmail({
      to: config.ADMIN_NOTIFICATION_EMAILS.join(','),
      subject: 'Sports Email Automation Error',
      body: `The sports email automation encountered an error:\n\n${errorMessage}\n\nTime: ${new Date()}\n\nPlease check the logs and fix the issue.`,
      name: config.EMAIL_FROM_NAME,
      replyTo: config.REPLY_TO_EMAIL,
      charset: 'UTF-8'
    });
  } catch (error) {
    console.error('Failed to send error notification:', error);
  }
}

function logEmailActivity(status, message) {
  try {
    console.log(`📝 Log: ${status} - ${message}`);
  } catch (error) {
    console.error('Failed to log activity:', error);
  }
}

function setupTriggers() {
  assertConfigured();
  removeTriggers();

  ScriptApp.newTrigger('refreshDailySignage')
    .timeBased()
    .everyDays(1)
    .atHour(0)
    .create();

  ScriptApp.newTrigger('runSundayDraftCycle')
    .timeBased()
    .everyWeeks(1)
    .onWeekDay(ScriptApp.WeekDay.SUNDAY)
    .atHour(8)
    .create();

  ScriptApp.newTrigger('sendApprovalReminder')
    .timeBased()
    .everyDays(1)
    .atHour(13)
    .create();

  ScriptApp.newTrigger('sendSportsEmails')
    .timeBased()
    .everyDays(1)
    .atHour(16)
    .create();

  console.log('✅ Triggers set up successfully. Signage refresh runs daily at midnight, draft review email runs Sunday at 8:00 AM, the approval reminder runs daily at 1:00 PM, and send dispatch runs daily at 4:00 PM.');
}

function removeTriggers() {
  const triggers = ScriptApp.getProjectTriggers().slice();
  triggers.forEach(trigger => {
    if (MANAGED_TRIGGER_FUNCTIONS.indexOf(trigger.getHandlerFunction()) !== -1) {
      ScriptApp.deleteTrigger(trigger);
    }
  });

  console.log('🗑️ Managed triggers removed.');
}

function testApprovedApiAccess() {
  const config = assertConfigured();
  const today = new Date();
  const upcomingMonday = getTargetMondayDate();
  const weekId = getCurrentWeekId();

  console.log(`📅 Today: ${Utilities.formatDate(today, config.TIMEZONE, 'EEEE, MMMM dd, yyyy')}`);
  console.log(`📅 Upcoming Monday: ${Utilities.formatDate(upcomingMonday, config.TIMEZONE, 'EEEE, MMMM dd, yyyy')}`);
  console.log(`🧪 Testing approved API access for week: ${weekId}`);

  const payload = fetchApprovedEmailPayloads(weekId, config);
  console.log('Approved state:', !!payload.approved);
  console.log('Delivery plan:', JSON.stringify(payload.delivery || {}));
  const emails = normalizeApprovedOutputs(payload, weekId);

  console.log('Middle School email found:', !!emails.middleSchool);
  console.log('Upper School email found:', !!emails.upperSchool);
  console.log('Already marked sent:', !!(payload.sent && payload.sent.sent));
  console.log('Currently claimed for sending:', !!(payload.sent && payload.sent.sending));

  if (emails.middleSchool) {
    console.log('Middle School subject:', emails.middleSchool.subject);
    console.log('Middle School email length:', emails.middleSchool.html.length, 'characters');
  }
  if (emails.upperSchool) {
    console.log('Upper School subject:', emails.upperSchool.subject);
    console.log('Upper School email length:', emails.upperSchool.html.length, 'characters');
  }
}
