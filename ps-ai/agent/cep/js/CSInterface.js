/* 最小 CSInterface 实现（CEP 内 window.__adobe_cep__ 提供底层能力） */
function CSInterface() {}
CSInterface.prototype.evalScript = function (script, callback) {
  if (!window.__adobe_cep__) { if (callback) callback('EvalScript error.'); return; }
  window.__adobe_cep__.evalScript(script, callback || function () {});
};
CSInterface.prototype.getHostEnvironment = function () {
  try { return JSON.parse(window.__adobe_cep__.getHostEnvironment()); } catch (e) { return {}; }
};
CSInterface.prototype.getSystemPath = function (p) {
  try { return window.__adobe_cep__.getSystemPath(p); } catch (e) { return ''; }
};