// Paste into the sheet: Extensions > Apps Script. Deploy > New deployment > Web app,
// Execute as: Me, Who has access: Anyone. Put the web app URL and the SECRET below into /etc/ifa-monitor.env
// as PASSWORD_LOG_URL and PASSWORD_LOG_SECRET. The app sends who/when/what only, never a password.
const SECRET = 'REPLACE_WITH_SECRET';
const TAB = 'Password log';

function doPost(e) {
  let d;
  try { d = JSON.parse(e.postData.contents); } catch (err) { return out({ ok: false }); }
  if (!d || d.secret !== SECRET) return out({ ok: false });
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  let sh = ss.getSheetByName(TAB);
  if (!sh) {
    sh = ss.insertSheet(TAB);
    sh.appendRow(['Time (IST)', 'Username', 'Name', 'Access', 'What happened', 'Done by']);
    sh.setFrozenRows(1);
    sh.getRange(1, 1, 1, 6).setFontWeight('bold');
  }
  sh.appendRow([d.time_ist, d.username, d.name, d.role, d.event, d.by].map(v => String(v || '').slice(0, 200)));
  return out({ ok: true });
}

function out(o) {
  return ContentService.createTextOutput(JSON.stringify(o)).setMimeType(ContentService.MimeType.JSON);
}
