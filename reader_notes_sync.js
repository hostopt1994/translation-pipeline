/* Local-first personal note storage with optional per-device Google Drive files. */
(() => {
  'use strict';
  const APP = 'common-texts-notes';
  const LEGACY_KEY = 'scripture-reader-span-notes-v1';
  const DEVICE_KEY = 'common-texts-note-device-v1';
  const CLOUD_CACHE_KEY = 'common-texts-note-cloud-cache-v1';
  const OAUTH_SCOPE = 'https://www.googleapis.com/auth/drive.appdata';
  const FILE_PREFIX = 'common-texts-notes-v1-';

  function jsonFromStorage(key, fallback) {
    try { return JSON.parse(localStorage.getItem(key) || 'null') || fallback; }
    catch (_) { return fallback; }
  }
  function makeId() {
    if (globalThis.crypto && typeof crypto.randomUUID === 'function') return crypto.randomUUID();
    return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, c => {
      const r = Math.random() * 16 | 0;
      return (c === 'x' ? r : (r & 3 | 8)).toString(16);
    });
  }
  function deviceFile() {
    let value = jsonFromStorage(DEVICE_KEY, null);
    if (value && value.schema === 1 && typeof value.deviceId === 'string' && value.notes) return value;
    const deviceId = makeId(), now = new Date().toISOString(), notes = {};
    const legacy = jsonFromStorage(LEGACY_KEY, {});
    for (const [key, text] of Object.entries(legacy)) {
      if (typeof text === 'string' && text.trim()) notes[key] = { text, updatedAt: now, deleted: false };
    }
    value = { schema: 1, app: APP, deviceId, deviceName: '', updatedAt: now, notes };
    localStorage.setItem(DEVICE_KEY, JSON.stringify(value));
    return value;
  }
  function allFiles() {
    const own = deviceFile();
    const cache = jsonFromStorage(CLOUD_CACHE_KEY, []);
    return [ ...(Array.isArray(cache) ? cache : []), own ];
  }
  function latestRecord(files) {
    const merged = {};
    for (const file of files) {
      if (!file || file.schema !== 1 || file.app !== APP || !file.notes) continue;
      for (const [key, candidate] of Object.entries(file.notes)) {
        if (!candidate || typeof candidate.updatedAt !== 'string') continue;
        const current = merged[key];
        if (!current || candidate.updatedAt > current.updatedAt ||
            (candidate.updatedAt === current.updatedAt && String(file.deviceId) > current.deviceId)) {
          merged[key] = { text: String(candidate.text || ''), updatedAt: candidate.updatedAt,
            deleted: Boolean(candidate.deleted), deviceId: String(file.deviceId || '') };
        }
      }
    }
    return merged;
  }
  function mergeDeviceFile(local, remote) {
    const merged = { ...local, notes: { ...(local.notes || {}) } };
    if (!remote || remote.schema !== 1 || remote.app !== APP || remote.deviceId !== local.deviceId) return merged;
    for (const [key, candidate] of Object.entries(remote.notes || {})) {
      const current = merged.notes[key];
      if (!current || (typeof candidate?.updatedAt === 'string' && candidate.updatedAt > current.updatedAt)) {
        merged.notes[key] = candidate;
      }
    }
    return merged;
  }
  function read() {
    const notes = {};
    for (const [key, value] of Object.entries(latestRecord(allFiles())))
      if (!value.deleted && value.text.trim()) notes[key] = value.text;
    return notes;
  }
  function write(key, text, deleted = false) {
    const own = deviceFile(), now = new Date().toISOString();
    own.notes[key] = { text: deleted ? '' : String(text), updatedAt: now, deleted };
    own.updatedAt = now;
    localStorage.setItem(DEVICE_KEY, JSON.stringify(own));
  }
  function status(message, ok = true) {
    window.dispatchEvent(new CustomEvent('common-texts-sync-status', { detail: { message, ok } }));
  }
  function getToken() {
    if (window.CommonTextsAndroidGoogleAuth) return new Promise((resolve, reject) => {
      const requestId = makeId();
      window.__commonTextsGoogleAuthCallback = (id, token, message) => {
        if (id !== requestId) return;
        delete window.__commonTextsGoogleAuthCallback;
        token ? resolve(token) : reject(new Error(message || 'Google sign-in was not completed.'));
      };
      window.CommonTextsAndroidGoogleAuth.requestAccessToken(requestId);
    });
    const clientId = window.COMMON_TEXTS_GOOGLE_CLIENT_ID;
    if (!clientId) return Promise.reject(new Error('Google Drive sync needs a configured web OAuth client ID.'));
    return new Promise((resolve, reject) => {
      function requestToken() {
        if (!window.google?.accounts?.oauth2) return reject(new Error('Google sign-in could not load. Check your connection and try again.'));
        const client = google.accounts.oauth2.initTokenClient({
          client_id: clientId, scope: OAUTH_SCOPE,
          callback: result => result?.access_token ? resolve(result.access_token) : reject(new Error(result?.error_description || result?.error || 'Google sign-in was not completed.')),
          error_callback: error => reject(new Error(error?.message || 'Google sign-in was not completed.'))
        });
        client.requestAccessToken({ prompt: '' });
      }
      if (window.google?.accounts?.oauth2) requestToken();
      else {
        const script = document.createElement('script');
        script.src = 'https://accounts.google.com/gsi/client';
        script.async = true; script.defer = true;
        script.onload = requestToken;
        script.onerror = () => reject(new Error('Google sign-in could not load. Check your connection and try again.'));
        document.head.append(script);
      }
    });
  }
  async function driveRequest(url, token, options = {}) {
    const response = await fetch(url, { ...options, headers: { Authorization: `Bearer ${token}`, ...(options.headers || {}) } });
    if (!response.ok) {
      const body = await response.text().catch(() => '');
      throw new Error(`Google Drive returned ${response.status}${body ? `: ${body.slice(0, 240)}` : ''}`);
    }
    return response;
  }
  async function sync() {
    status('Connecting to Google Drive…');
    try {
      const token = await getToken();
      let own = deviceFile();
      const filename = FILE_PREFIX + own.deviceId + '.json';
      const query = encodeURIComponent(`name contains '${FILE_PREFIX}' and trashed=false`);
      let files = [], pageToken = '';
      do {
        const tokenPart = pageToken ? `&pageToken=${encodeURIComponent(pageToken)}` : '';
        const listing = await driveRequest(`https://www.googleapis.com/drive/v3/files?spaces=appDataFolder&q=${query}&pageSize=1000&fields=nextPageToken,files(id,name,modifiedTime)${tokenPart}`, token);
        const page = await listing.json();
        files.push(...(page.files || []));pageToken=page.nextPageToken || '';
      } while (pageToken);
      files = files.filter(file => file.name?.startsWith(FILE_PREFIX));
      const remote = [];
      for (const file of files) {
        const response = await driveRequest(`https://www.googleapis.com/drive/v3/files/${encodeURIComponent(file.id)}?alt=media`, token);
        const data = await response.json();
        if (data?.schema === 1 && data.app === APP && data.notes) remote.push(data);
      }
      const ownDriveFile = files.find(file => file.name === filename);
      own = mergeDeviceFile(own, remote.find(file => file.deviceId === own.deviceId));
      localStorage.setItem(DEVICE_KEY, JSON.stringify(own));
      const body = JSON.stringify(own);
      if (ownDriveFile) {
        await driveRequest(`https://www.googleapis.com/upload/drive/v3/files/${encodeURIComponent(ownDriveFile.id)}?uploadType=media`, token,
          { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body });
      } else {
        const boundary = 'ctnotes_' + makeId().replaceAll('-', '');
        const metadata = JSON.stringify({ name: filename, parents: ['appDataFolder'], mimeType: 'application/json' });
        const payload = `--${boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n${metadata}\r\n--${boundary}\r\nContent-Type: application/json\r\n\r\n${body}\r\n--${boundary}--`;
        await driveRequest('https://www.googleapis.com/upload/drive/v3/files?uploadType=multipart&fields=id', token,
          { method: 'POST', headers: { 'Content-Type': `multipart/related; boundary=${boundary}` }, body: payload });
      }
      remote.push(own);
      localStorage.setItem(CLOUD_CACHE_KEY, JSON.stringify(remote.filter(file => file.deviceId !== own.deviceId)));
      window.dispatchEvent(new Event('common-texts-notes-changed'));
      window.dispatchEvent(new Event('reader-notes-updated'));
      status(`Synced notes from ${remote.length} device${remote.length === 1 ? '' : 's'}.`);
      return true;
    } catch (error) {
      status(error?.message || 'Could not sync notes with Google Drive.', false);
      return false;
    }
  }
  window.CommonTextsNoteStore = { read, write, sync, deviceId: () => deviceFile().deviceId };
})();
