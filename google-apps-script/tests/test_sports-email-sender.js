const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const senderSource = fs.readFileSync(path.join(__dirname, '..', 'sports-email-sender.gs'), 'utf8');
const troubleshootingSource = fs.readFileSync(path.join(__dirname, '..', 'troubleshooting-functions.gs'), 'utf8');

function isoDateFromUtcDate(date) {
  return `${date.getUTCFullYear()}-${String(date.getUTCMonth() + 1).padStart(2, '0')}-${String(date.getUTCDate()).padStart(2, '0')}`;
}

function addDaysIso(isoDate, days) {
  const [year, month, day] = isoDate.split('-').map(Number);
  const date = new Date(Date.UTC(year, month - 1, day));
  date.setUTCDate(date.getUTCDate() + days);
  return isoDateFromUtcDate(date);
}

function currentMondayIso(isoDate) {
  const [year, month, day] = isoDate.split('-').map(Number);
  const date = new Date(Date.UTC(year, month - 1, day));
  const utcDay = date.getUTCDay();
  const isoWeekday = utcDay === 0 ? 7 : utcDay;
  return addDaysIso(isoDate, -(isoWeekday - 1));
}

function makeResponse(status, payload) {
  return {
    getResponseCode() {
      return status;
    },
    getContentText() {
      return JSON.stringify(payload);
    },
  };
}

function buildHarness(options = {}) {
  const weekId = options.weekId || '2026-03-09';
  const todayIso = options.todayIso || '2026-03-08';
  const signageDayId = options.signageDayId || todayIso;
  const isoWeekday = options.isoWeekday || 7;
  const senderDelivery = options.delivery || {
    mode: 'default',
    send_on: options.deliverySendOn || todayIso,
    send_time: '16:00',
  };
  const ingestWeekDelivery = options.ingestWeekDelivery || senderDelivery;
  const ingestChanges = options.ingestChanges;
  const backendState = {
    sent: options.sent || { sent: false, sent_at: '', sent_by: '', sending: false, sending_at: '', sending_by: '' },
    finalizeAttempts: 0,
    ingestCalls: 0,
    signageRefreshCalls: 0,
    backendPingCalls: 0,
    activityCalls: [],
    failIngest: Boolean(options.failIngest),
    failSignageRefresh: Boolean(options.failSignageRefresh),
    ingestAction: options.ingestAction || 'created',
    weekId,
    todayIso,
    signageDayId,
    isoWeekday,
    approved: options.senderApproved !== false,
    audienceEventCounts: options.audienceEventCounts || null,
    delivery: senderDelivery,
    finalizeSuccess: Boolean(options.finalizeSuccess),
    senderOutputs: options.senderOutputs || {
      'middle-school': { audience: 'middle-school', subject: 'MS Sports', html: '<p>MS</p>', source_event_count: 3, rendered_occurrence_count: 3 },
      'upper-school': { audience: 'upper-school', subject: 'US Sports', html: '<p>US</p>', source_event_count: 3, rendered_occurrence_count: 3 },
    },
  };
  const deliveries = [];
  const adminEmails = [];
  const properties = {
    API_BASE_URL: 'https://example.test',
    AUTOMATION_API_KEY: 'secret-key',
  };
  backendState.remoteConfig = {
    admin_notification_emails: ['admin@example.test'],
    email_from_name: 'Student Leadership',
    reply_to_email: 'studentleader@kentdenver.org',
    timezone: 'America/Denver',
    email_recipients: {
      middle_school: { to: 'middle@example.test', bcc: ['middlebcc@example.test'] },
      upper_school: { to: 'upper@example.test', bcc: ['upperbcc@example.test'] },
    },
  };
  const triggers = (options.triggers || []).map((handlerFunction) => ({
    getHandlerFunction() {
      return handlerFunction;
    },
    getTriggerSource() {
      return 'CLOCK';
    },
  }));

  const sandbox = {
    console,
    Date: options.Date || Date,
    MailApp: {
      sendEmail(opts) {
        if ((opts.to || '').includes('admin@example.test')) {
          adminEmails.push(opts);
          return;
        }
        deliveries.push(opts);
      },
    },
    PropertiesService: {
      getScriptProperties() {
        return {
          getProperty(name) {
            return properties[name] || '';
          },
          setProperty(name, value) {
            properties[name] = value;
          },
        };
      },
    },
    ContentService: {
      MimeType: { JSON: 'application/json' },
      createTextOutput(text) {
        return {
          text,
          mimeType: '',
          setMimeType(mimeType) {
            this.mimeType = mimeType;
            return this;
          },
          getContent() {
            return this.text;
          },
        };
      },
    },
    Session: {
      getActiveUser() {
        return {
          getEmail() {
            return 'tester@example.test';
          },
        };
      },
    },
    UrlFetchApp: {
      fetch(url, options = {}) {
        if (url.endsWith('/api/emails/automation/ping')) {
          backendState.backendPingCalls += 1;
          return makeResponse(200, {
            ok: true,
            status: 'pong',
            service: 'sl-emails',
            actor: (options.headers && options.headers['X-Email-Actor']) || 'google-apps-script',
            checked_at: '2026-03-09T16:00:00Z',
          });
        }

        if (url.endsWith('/api/emails/automation/settings')) {
          return makeResponse(200, { ok: true, config: backendState.remoteConfig });
        }

        if (url.includes('/api/emails/automation/weeks/') && url.endsWith('/activity')) {
          backendState.activityCalls.push(JSON.parse(options.payload || '{}'));
          return makeResponse(200, { ok: true });
        }

        if (url.includes('/api/signage/automation/days/')) {
          backendState.signageRefreshCalls += 1;
          if (backendState.failSignageRefresh) {
            return makeResponse(503, { ok: false, error: 'signage refresh failed' });
          }

          return makeResponse(200, {
            ok: true,
            day_id: backendState.signageDayId,
            action: backendState.signageRefreshCalls === 1 ? 'created' : 'refreshed',
            reason: backendState.signageRefreshCalls === 1 ? 'created_from_sources' : 'replaced_existing_snapshot',
            source_summary: {
              athletics_events: 1,
              arts_events: 1,
              total_events: 2,
            },
            day: { date: backendState.signageDayId },
          });
        }

        if (url.includes('/api/emails/automation/weeks/')) {
          backendState.ingestCalls += 1;
          if (backendState.failIngest) {
            return makeResponse(503, { ok: false, error: 'scheduled ingest failed' });
          }

          return makeResponse(200, {
            ok: true,
            week_id: backendState.weekId,
            action: backendState.ingestAction,
            reason: backendState.ingestAction === 'created' ? 'created_from_sources' : 'existing_draft',
            source_summary: {
              athletics_events: backendState.ingestAction === 'created' ? 2 : 0,
              arts_events: backendState.ingestAction === 'created' ? 1 : 0,
              total_events: backendState.ingestAction === 'created' ? 3 : 0,
            },
            week: { week_id: backendState.weekId, delivery: ingestWeekDelivery },
            ...(ingestChanges ? { changes: ingestChanges } : {}),
          });
        }

        if (url.endsWith('/sender-output')) {
          return makeResponse(200, {
            ok: true,
            approved: backendState.approved,
            week_id: backendState.weekId,
            outputs: backendState.senderOutputs,
            sent: { ...backendState.sent },
            delivery: { ...backendState.delivery },
            ...(backendState.audienceEventCounts ? { audience_event_counts: backendState.audienceEventCounts } : {}),
          });
        }

        if (!url.endsWith('/sent')) {
          throw new Error(`Unexpected fetch URL: ${url}`);
        }

        const payload = JSON.parse(options.payload || '{}');
        if (payload.state === 'sending') {
          if (backendState.sent.sent) {
            return makeResponse(200, { ok: true, sent: { ...backendState.sent } });
          }
          if (backendState.sent.sending) {
            return makeResponse(409, { ok: false, error: 'Week is already claimed for sending by google-apps-script at 2026-03-09T16:00:00Z' });
          }
          backendState.sent = {
            sent: false,
            sent_at: '',
            sent_by: '',
            sending: true,
            sending_at: '2026-03-09T16:00:00Z',
            sending_by: 'google-apps-script',
          };
          return makeResponse(200, { ok: true, sent: { ...backendState.sent } });
        }

        if (payload.state === 'sent') {
          backendState.finalizeAttempts += 1;
          if (backendState.finalizeSuccess) {
            backendState.sent = {
              sent: true,
              sent_at: '2026-03-09T16:01:00Z',
              sent_by: 'google-apps-script',
              sending: false,
              sending_at: '',
              sending_by: '',
            };
            return makeResponse(200, { ok: true, sent: { ...backendState.sent } });
          }
          return makeResponse(503, { ok: false, error: 'backend unavailable while recording sent-state' });
        }

        return makeResponse(400, { ok: false, error: 'unexpected state' });
      },
    },
    Utilities: {
      formatDate(date, _timezone, format) {
        const value = date instanceof Date ? date : new Date(date);
        const isoUtc = `${value.getUTCFullYear()}-${String(value.getUTCMonth() + 1).padStart(2, '0')}-${String(value.getUTCDate()).padStart(2, '0')}`;
        const weekdayNames = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];
        const monthNames = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];
        const monthShort = ['jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec'];

        if (format === 'u') return String(backendState.isoWeekday);
        if (format === 'yyyy-MM-dd') {
          if (value.getUTCHours() || value.getUTCMinutes() || value.getUTCSeconds() || value.getUTCMilliseconds()) {
            return backendState.todayIso;
          }
          return isoUtc;
        }
        if (format === 'MMMdd') {
          return `${monthShort[value.getUTCMonth()]}${String(value.getUTCDate()).padStart(2, '0')}`;
        }
        if (format === 'EEEE, MMMM dd, yyyy') {
          return `${weekdayNames[value.getUTCDay()]}, ${monthNames[value.getUTCMonth()]} ${String(value.getUTCDate()).padStart(2, '0')}, ${value.getUTCFullYear()}`;
        }
        return isoUtc;
      },
    },
    ScriptApp: {
      WeekDay: { SUNDAY: 'SUNDAY' },
      getProjectTriggers() {
        return triggers;
      },
      deleteTrigger(trigger) {
        const index = triggers.indexOf(trigger);
        if (index >= 0) {
          triggers.splice(index, 1);
        }
      },
      newTrigger(handlerFunction) {
        const trigger = {
          handlerFunction,
          getHandlerFunction() {
            return handlerFunction;
          },
          getTriggerSource() {
            return 'CLOCK';
          },
        };
        return {
          timeBased() { return this; },
          everyDays() { return this; },
          everyWeeks() { return this; },
          onWeekDay() { return this; },
          atHour(hour) {
            trigger.hour = hour;
            return this;
          },
          create() {
            triggers.push(trigger);
            return trigger;
          },
        };
      },
    },
    Logger: { log() {} },
  };

  vm.createContext(sandbox);
  vm.runInContext(
    `${senderSource}\n${troubleshootingSource}\nthis.__exports = { refreshDailySignage, runSundayDraftCycle, sendApprovalReminder, sendSportsEmails, sendSportsEmailsManualForWeek, doPost, debugBackendConnection, setupTriggers, removeTriggers, validateConfiguration, getEffectiveConfig, getTargetMondayDate, getCurrentWeekId, getCurrentSignageDayId, resolveSendDispatch, CONFIG };`,
    sandbox
  );

  return { exports: sandbox.__exports, backendState, deliveries, adminEmails, triggers, properties };
}

function parseJsonOutput(output) {
  return JSON.parse(output.getContent());
}

test('configuration validation fails fast when script properties are missing', () => {
  const harness = buildHarness();
  delete harness.properties.AUTOMATION_API_KEY;

  const result = harness.exports.validateConfiguration();

  assert.equal(result.ok, false);
  assert.match(result.missing.join(','), /AUTOMATION_API_KEY/);
});

test('rerun does not resend when sent finalization fails after delivery', () => {
  const harness = buildHarness({
    todayIso: '2026-03-08',
    isoWeekday: 7,
    delivery: { mode: 'default', send_on: '2026-03-08', send_time: '16:00' },
  });

  harness.exports.sendSportsEmails();

  assert.equal(harness.deliveries.length, 2);
  assert.equal(harness.adminEmails.length, 1);
  assert.equal(harness.backendState.sent.sent, false);
  assert.equal(harness.backendState.sent.sending, true);
  assert.match(harness.adminEmails[0].body, /remains claimed as sending to prevent duplicate reruns/i);

  harness.exports.sendSportsEmails();

  assert.equal(harness.deliveries.length, 2);
  assert.equal(harness.adminEmails.length, 2);
  assert.equal(harness.backendState.finalizeAttempts, 1);
  assert.match(harness.adminEmails[1].body, /already claimed for sending/i);
});

test('dispatcher sends postponed weeks on the scheduled weekday', () => {
  const harness = buildHarness({
    todayIso: '2026-03-10',
    isoWeekday: 2,
    delivery: { mode: 'postpone', send_on: '2026-03-10', send_time: '16:00' },
  });

  harness.exports.sendSportsEmails();

  assert.equal(harness.deliveries.length, 2);
  assert.equal(harness.backendState.finalizeAttempts, 1);
});

test('dispatcher sends default week on sunday without timezone date rollback', () => {
  class FixedDate extends Date {
    constructor(...args) {
      if (args.length) {
        super(...args);
        return;
      }
      super('2026-04-12T22:51:25Z');
    }
    static now() {
      return new Date('2026-04-12T22:51:25Z').getTime();
    }
  }

  const harness = buildHarness({
    Date: FixedDate,
    weekId: '2026-04-13',
    todayIso: '2026-04-12',
    isoWeekday: 6,
    delivery: { mode: 'default', send_on: '2026-04-12', send_time: '16:00' },
  });

  harness.exports.sendSportsEmails();

  assert.equal(harness.deliveries.length, 2);
  assert.equal(harness.backendState.finalizeAttempts, 1);
});

test('dispatch calendar does not roll local dates backward across a full year', () => {
  const start = new Date(Date.UTC(2026, 0, 1));
  const end = new Date(Date.UTC(2026, 11, 31));

  for (const current = new Date(start); current <= end; current.setUTCDate(current.getUTCDate() + 1)) {
    const todayIso = isoDateFromUtcDate(current);
    const harness = buildHarness({ todayIso });
    const dispatch = harness.exports.resolveSendDispatch(harness.exports.getEffectiveConfig());
    const isoWeekday = current.getUTCDay() === 0 ? 7 : current.getUTCDay();

    assert.equal(dispatch.todayIso, todayIso);
    if (isoWeekday === 7) {
      assert.deepEqual(
        { shouldAttempt: dispatch.shouldAttempt, dayType: dispatch.dayType, weekId: dispatch.weekId, requiredMode: dispatch.requiredMode },
        { shouldAttempt: true, dayType: 'sunday', weekId: addDaysIso(todayIso, 1), requiredMode: 'default' }
      );
    } else if (isoWeekday >= 1 && isoWeekday <= 4) {
      assert.deepEqual(
        { shouldAttempt: dispatch.shouldAttempt, dayType: dispatch.dayType, weekId: dispatch.weekId, requiredMode: dispatch.requiredMode },
        { shouldAttempt: true, dayType: 'weekday', weekId: currentMondayIso(todayIso), requiredMode: 'postpone' }
      );
    } else {
      assert.deepEqual(
        { shouldAttempt: dispatch.shouldAttempt, dayType: dispatch.dayType, weekId: dispatch.weekId, requiredMode: dispatch.requiredMode },
        { shouldAttempt: false, dayType: 'off', weekId: '', requiredMode: '' }
      );
    }
  }
});

test('dispatcher no-ops for skipped weeks', () => {
  const harness = buildHarness({
    todayIso: '2026-03-10',
    isoWeekday: 2,
    delivery: { mode: 'skip', send_on: '', send_time: '16:00' },
  });

  harness.exports.sendSportsEmails();

  assert.equal(harness.deliveries.length, 0);
  assert.equal(harness.backendState.activityCalls[0].status, 'skipped');
});

test('web app doPost rejects bad requests', () => {
  const harness = buildHarness();

  const ping = parseJsonOutput(harness.exports.doPost({
    postData: { contents: JSON.stringify({ action: 'ping', automation_key: 'secret-key', actor: 'admin-ui' }) },
  }));
  const badAction = parseJsonOutput(harness.exports.doPost({
    postData: { contents: JSON.stringify({ action: 'unknown', automation_key: 'secret-key', week_id: '2026-03-09' }) },
  }));
  const badKey = parseJsonOutput(harness.exports.doPost({
    postData: { contents: JSON.stringify({ action: 'send_sports_email', automation_key: 'wrong', week_id: '2026-03-09' }) },
  }));
  const badWeek = parseJsonOutput(harness.exports.doPost({
    postData: { contents: JSON.stringify({ action: 'send_sports_email', automation_key: 'secret-key', week_id: 'not-a-date' }) },
  }));

  assert.equal(ping.ok, true);
  assert.equal(ping.status, 'pong');
  assert.equal(badAction.ok, false);
  assert.match(badAction.error, /unsupported action/i);
  assert.equal(badKey.ok, false);
  assert.match(badKey.error, /invalid automation key/i);
  assert.equal(badWeek.ok, false);
  assert.match(badWeek.error, /week_id/i);
  assert.equal(harness.deliveries.length, 0);
});

test('debugBackendConnection pings backend and fetches automation settings without sending', () => {
  const harness = buildHarness();

  harness.exports.debugBackendConnection();

  assert.equal(harness.backendState.backendPingCalls, 1);
  assert.equal(harness.deliveries.length, 0);
});

test('web app doPost manually sends approved week outside scheduled window', () => {
  const harness = buildHarness({
    todayIso: '2026-03-13',
    isoWeekday: 5,
    finalizeSuccess: true,
    delivery: { mode: 'default', send_on: '2026-03-08', send_time: '16:00' },
  });

  const payload = parseJsonOutput(harness.exports.doPost({
    postData: {
      contents: JSON.stringify({
        action: 'send_sports_email',
        automation_key: 'secret-key',
        week_id: '2026-03-09',
        actor: 'admin-ui',
      }),
    },
  }));

  assert.equal(payload.ok, true);
  assert.equal(payload.status, 'sent');
  assert.equal(payload.week_id, '2026-03-09');
  assert.equal(harness.deliveries.length, 2);
  assert.equal(harness.backendState.sent.sent, true);
  assert.equal(harness.backendState.finalizeAttempts, 1);
});

test('web app manual send rejects skipped unapproved sent and claimed weeks', () => {
  const skipped = buildHarness({
    finalizeSuccess: true,
    delivery: { mode: 'skip', send_on: '', send_time: '16:00' },
  });
  const skippedPayload = parseJsonOutput(skipped.exports.doPost({
    postData: { contents: JSON.stringify({ action: 'send_sports_email', automation_key: 'secret-key', week_id: '2026-03-09' }) },
  }));
  assert.equal(skippedPayload.ok, false);
  assert.match(skippedPayload.message || skippedPayload.error, /no email this week/i);
  assert.equal(skipped.deliveries.length, 0);

  const unapproved = buildHarness({ senderApproved: false, finalizeSuccess: true });
  const unapprovedPayload = parseJsonOutput(unapproved.exports.doPost({
    postData: { contents: JSON.stringify({ action: 'send_sports_email', automation_key: 'secret-key', week_id: '2026-03-09' }) },
  }));
  assert.equal(unapprovedPayload.ok, false);
  assert.match(unapprovedPayload.message || unapprovedPayload.error, /not approved/i);
  assert.equal(unapproved.deliveries.length, 0);
  assert.equal(unapproved.adminEmails.length, 0, 'a manual send reports back to the dashboard instead of emailing admins');

  const sent = buildHarness({
    finalizeSuccess: true,
    sent: { sent: true, sent_at: '2026-03-09T16:00:00Z', sent_by: 'sender', sending: false, sending_at: '', sending_by: '' },
  });
  const sentPayload = parseJsonOutput(sent.exports.doPost({
    postData: { contents: JSON.stringify({ action: 'send_sports_email', automation_key: 'secret-key', week_id: '2026-03-09' }) },
  }));
  assert.equal(sentPayload.ok, false);
  assert.match(sentPayload.message || sentPayload.error, /already marked sent/i);
  assert.equal(sent.deliveries.length, 0);

  const claimed = buildHarness({
    finalizeSuccess: true,
    sent: { sent: false, sent_at: '', sent_by: '', sending: true, sending_at: '2026-03-09T16:00:00Z', sending_by: 'sender' },
  });
  const claimedPayload = parseJsonOutput(claimed.exports.doPost({
    postData: { contents: JSON.stringify({ action: 'send_sports_email', automation_key: 'secret-key', week_id: '2026-03-09' }) },
  }));
  assert.equal(claimedPayload.ok, false);
  assert.match(claimedPayload.error, /already claimed/i);
  assert.equal(claimed.deliveries.length, 0);
});

test('sunday draft cycle emails review link when a draft is created', () => {
  const harness = buildHarness({ ingestAction: 'created' });

  harness.exports.runSundayDraftCycle();

  assert.equal(harness.backendState.ingestCalls, 1);
  assert.equal(harness.adminEmails.length, 1);
  assert.match(harness.adminEmails[0].subject, /Review sports email draft/i);
  assert.match(harness.adminEmails[0].body, /2026-03-09/);
  assert.match(harness.adminEmails[0].body, /3 imported events/i);
  assert.match(harness.adminEmails[0].htmlBody, /emails\?week=2026-03-09/i);
  assert.equal(harness.backendState.activityCalls[0].event_type, 'review_notification');
  assert.equal(harness.backendState.activityCalls[0].status, 'success');
});

test('daily signage refresh hits the app-owned signage endpoint', () => {
  const harness = buildHarness();

  harness.exports.refreshDailySignage();

  assert.equal(harness.backendState.signageRefreshCalls, 1);
  assert.equal(harness.adminEmails.length, 0);
});

test('sunday draft cycle still emails review link when draft already exists', () => {
  const harness = buildHarness({ ingestAction: 'skipped' });

  harness.exports.runSundayDraftCycle();

  assert.equal(harness.backendState.ingestCalls, 1);
  assert.equal(harness.adminEmails.length, 1);
  assert.match(harness.adminEmails[0].subject, /existing sports email draft/i);
  assert.match(harness.adminEmails[0].body, /left it unchanged/i);
  assert.match(harness.adminEmails[0].htmlBody, /emails\?week=2026-03-09/i);
});

test('sunday draft cycle suppresses review email when skipped week already exists', () => {
  const harness = buildHarness({
    ingestAction: 'skipped',
    ingestWeekDelivery: { mode: 'skip', send_on: '', send_time: '16:00' },
  });

  harness.exports.runSundayDraftCycle();

  assert.equal(harness.adminEmails.length, 0);
  assert.equal(harness.backendState.activityCalls[0].event_type, 'review_notification');
  assert.equal(harness.backendState.activityCalls[0].status, 'suppressed');
});

test('sunday draft cycle sends admin error email on backend failure', () => {
  const harness = buildHarness({ failIngest: true });

  harness.exports.runSundayDraftCycle();

  assert.equal(harness.backendState.ingestCalls, 1);
  assert.equal(harness.adminEmails.length, 1);
  assert.match(harness.adminEmails[0].subject, /Automation Error/i);
  assert.match(harness.adminEmails[0].body, /draft cycle/i);
  assert.equal(harness.backendState.activityCalls[0].status, 'failed');
});

test('setupTriggers creates the managed triggers and removes existing managed ones', () => {
  const harness = buildHarness({ triggers: ['refreshDailySignage', 'sendSportsEmails', 'runSundayDraftCycle', 'sendApprovalReminder', 'otherHandler'] });

  harness.exports.setupTriggers();

  const handlers = harness.triggers.map((trigger) => trigger.getHandlerFunction()).sort();
  assert.deepEqual(handlers, ['otherHandler', 'refreshDailySignage', 'runSundayDraftCycle', 'sendApprovalReminder', 'sendSportsEmails']);
  const reminder = harness.triggers.find((trigger) => trigger.getHandlerFunction() === 'sendApprovalReminder');
  const sender = harness.triggers.find((trigger) => trigger.getHandlerFunction() === 'sendSportsEmails');
  assert.ok(reminder.hour < sender.hour, 'the reminder runs before the send window');
});

test('approval reminder emails admins when today\'s scheduled week is unapproved', () => {
  const harness = buildHarness({ senderApproved: false, audienceEventCounts: { 'middle-school': 0, 'upper-school': 12 } });

  harness.exports.sendApprovalReminder();

  assert.equal(harness.adminEmails.length, 1);
  assert.match(harness.adminEmails[0].subject, /Reminder: approve the weekly email for 2026-03-09/);
  assert.match(harness.adminEmails[0].body, /\/emails\?week=2026-03-09/);
  assert.equal(harness.deliveries.length, 0);
});

test('approval reminder stays quiet when approved, empty, postponed, or off-day', () => {
  const approved = buildHarness({ audienceEventCounts: { 'middle-school': 3, 'upper-school': 3 } });
  approved.exports.sendApprovalReminder();
  assert.equal(approved.adminEmails.length, 0);

  const empty = buildHarness({ senderApproved: false, audienceEventCounts: { 'middle-school': 0, 'upper-school': 0 } });
  empty.exports.sendApprovalReminder();
  assert.equal(empty.adminEmails.length, 0);

  const postponed = buildHarness({ senderApproved: false, delivery: { mode: 'postpone', send_on: '2026-03-11', send_time: '16:00' } });
  postponed.exports.sendApprovalReminder();
  assert.equal(postponed.adminEmails.length, 0);

  const friday = buildHarness({ senderApproved: false, todayIso: '2026-03-13', isoWeekday: 5 });
  friday.exports.sendApprovalReminder();
  assert.equal(friday.adminEmails.length, 0);
});

test('dispatcher tells admins when a scheduled week was skipped for lack of approval', () => {
  const harness = buildHarness({ senderApproved: false, audienceEventCounts: { 'middle-school': 4, 'upper-school': 9 } });

  harness.exports.sendSportsEmails();

  assert.equal(harness.deliveries.length, 0);
  assert.equal(harness.adminEmails.length, 1);
  assert.match(harness.adminEmails[0].subject, /was not sent: not approved/);
  assert.equal(harness.backendState.activityCalls[0].status, 'skipped');

  const empty = buildHarness({ senderApproved: false, audienceEventCounts: { 'middle-school': 0, 'upper-school': 0 } });
  empty.exports.sendSportsEmails();
  assert.equal(empty.adminEmails.length, 0, 'a week with nothing to send needs no alert');
});

test('timezone helpers derive monday and day ids from configured timezone dates', () => {
  class FixedDate extends Date {
    constructor(...args) {
      if (args.length) {
        super(...args);
        return;
      }
      super('2026-03-08T23:30:00Z');
    }
    static now() {
      return new Date('2026-03-08T23:30:00Z').getTime();
    }
  }

  const harness = buildHarness({ Date: FixedDate, todayIso: '2026-03-08', isoWeekday: 7 });
  harness.properties.TIMEZONE = 'America/Denver';

  const monday = harness.exports.getTargetMondayDate();

  assert.ok(monday instanceof Date);
  assert.equal(harness.exports.getCurrentWeekId(), '2026-03-09');
  assert.equal(harness.exports.getCurrentSignageDayId(), '2026-03-08');
});

test('apps script sources use app-owned ingest, approved sender flow, and script properties', () => {
  assert.doesNotMatch(senderSource, /raw\.githubusercontent/);
  assert.doesNotMatch(troubleshootingSource, /raw\.githubusercontent/);
  assert.match(senderSource, /automation\/settings/);
  assert.match(senderSource, /scheduled-ingest/);
  assert.match(senderSource, /api\/signage\/automation\/days/);
  assert.match(senderSource, /sender-output/);
  assert.match(senderSource, /PropertiesService/);
  assert.match(troubleshootingSource, /validateConfiguration/);
});

test('dispatcher skips middle-school email when middle school has no events', () => {
  const harness = buildHarness({
    todayIso: '2026-03-08',
    isoWeekday: 7,
    finalizeSuccess: true,
    delivery: { mode: 'default', send_on: '2026-03-08', send_time: '16:00' },
    senderOutputs: {
      'middle-school': { audience: 'middle-school', subject: 'MS Sports', html: '<p>MS</p>', source_event_count: 0, rendered_occurrence_count: 0 },
      'upper-school': { audience: 'upper-school', subject: 'US Sports', html: '<p>US</p>', source_event_count: 2, rendered_occurrence_count: 2 },
    },
  });

  harness.exports.sendSportsEmails();

  assert.equal(harness.deliveries.length, 1);
  assert.equal(harness.deliveries[0].to, 'upper@example.test');
  assert.equal(harness.backendState.sent.sent, true);
});

test('dispatcher skips upper-school email when upper school has no events', () => {
  const harness = buildHarness({
    todayIso: '2026-03-08',
    isoWeekday: 7,
    finalizeSuccess: true,
    delivery: { mode: 'default', send_on: '2026-03-08', send_time: '16:00' },
    senderOutputs: {
      'middle-school': { audience: 'middle-school', subject: 'MS Sports', html: '<p>MS</p>', source_event_count: 3, rendered_occurrence_count: 3 },
      'upper-school': { audience: 'upper-school', subject: 'US Sports', html: '<p>US</p>', source_event_count: 0, rendered_occurrence_count: 0 },
    },
  });

  harness.exports.sendSportsEmails();

  assert.equal(harness.deliveries.length, 1);
  assert.equal(harness.deliveries[0].to, 'middle@example.test');
  assert.equal(harness.backendState.sent.sent, true);
});

test('dispatcher sends no emails and does not claim send lock when both audiences have no events', () => {
  const harness = buildHarness({
    todayIso: '2026-03-08',
    isoWeekday: 7,
    finalizeSuccess: true,
    delivery: { mode: 'default', send_on: '2026-03-08', send_time: '16:00' },
    senderOutputs: {
      'middle-school': { audience: 'middle-school', subject: 'MS Sports', html: '<p>MS</p>', source_event_count: 0, rendered_occurrence_count: 0 },
      'upper-school': { audience: 'upper-school', subject: 'US Sports', html: '<p>US</p>', source_event_count: 0, rendered_occurrence_count: 0 },
    },
  });

  harness.exports.sendSportsEmails();

  assert.equal(harness.deliveries.length, 0);
  assert.equal(harness.backendState.sent.sending, false);
  assert.equal(harness.backendState.sent.sent, false);
  const skippedCall = harness.backendState.activityCalls.at(-1);
  assert.equal(skippedCall.status, 'skipped');
  assert.match(skippedCall.message, /no events/i);
  assert.deepEqual(skippedCall.details.audience_counts, { 'middle-school': 0, 'upper-school': 0 });
  assert.equal(typeof skippedCall.details.delivery, 'object');
  assert.equal(skippedCall.details.approved, true);
});

test('dispatcher sends both emails when rendered_occurrence_count is absent from backend payload', () => {
  const harness = buildHarness({
    todayIso: '2026-03-08',
    isoWeekday: 7,
    finalizeSuccess: true,
    delivery: { mode: 'default', send_on: '2026-03-08', send_time: '16:00' },
    senderOutputs: {
      'middle-school': { audience: 'middle-school', subject: 'MS Sports', html: '<p>MS</p>' },
      'upper-school': { audience: 'upper-school', subject: 'US Sports', html: '<p>US</p>' },
    },
  });

  harness.exports.sendSportsEmails();

  // A missing rendered_occurrence_count must NOT silently suppress sending.
  assert.equal(harness.deliveries.length, 2);
  assert.equal(harness.backendState.sent.sent, true);
});

test('sunday review email lists source changes after a refresh', () => {
  const harness = buildHarness({
    ingestAction: 'refreshed',
    ingestChanges: {
      total: 3,
      counts: { added: 1, removed: 1, time_changed: 1 },
      items: [
        { type: 'time_changed', label: 'Basketball - Varsity vs. <Kent> · Tue Mar 10', detail: '4:00 PM → 5:30 PM; kept your edit (6:00 PM)' },
        { type: 'added', label: 'Spring Concert · Wed Mar 11', detail: '7:00 PM · PAC' },
        { type: 'removed', label: 'Golf - Varsity · Thu Mar 12', detail: 'No longer on the source calendar for this week; hidden' },
      ],
    },
  });

  harness.exports.runSundayDraftCycle();

  assert.equal(harness.adminEmails.length, 1);
  const [email] = harness.adminEmails;
  assert.match(email.subject, /refreshed sports email draft for 2026-03-09 \(3 changes\)/i);
  assert.match(email.body, /New \(1\)\n- Spring Concert · Wed Mar 11: 7:00 PM · PAC/);
  assert.match(email.body, /Time changed \(1\)\n- Basketball - Varsity vs\. <Kent> · Tue Mar 10: 4:00 PM → 5:30 PM; kept your edit \(6:00 PM\)/);
  assert.ok(email.body.indexOf('New (1)') < email.body.indexOf('Time changed (1)'));
  assert.match(email.htmlBody, /vs\. &lt;Kent&gt;/);
  assert.doesNotMatch(email.htmlBody, /<Kent>/);
  assert.match(email.htmlBody, /No longer listed/);
});

test('sunday review email says so when a refresh found no source changes', () => {
  const harness = buildHarness({ ingestAction: 'refreshed', ingestChanges: { total: 0, counts: {}, items: [] } });

  harness.exports.runSundayDraftCycle();

  assert.match(harness.adminEmails[0].subject, /refreshed sports email draft for 2026-03-09$/i);
  assert.match(harness.adminEmails[0].body, /No changes on the source calendars/);
});
