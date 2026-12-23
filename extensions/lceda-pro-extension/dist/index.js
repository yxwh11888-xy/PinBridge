/**
 * PinBridge — JLCEDA Pro / EasyEDA Pro Extension Entry (v0.4.0)
 * Connects the active JLCEDA Pro Schematic/PCB editor to local PinBridge Studio (http://127.0.0.1:8765).
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) {
    module.exports = factory();
  } else {
    var api = factory();
    for (var k in api) {
      if (Object.prototype.hasOwnProperty.call(api, k)) {
        root[k] = api[k];
      }
    }
  }
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  var STUDIO_BASE = 'http://127.0.0.1:8765';

  async function _checkStudioAlive() {
    try {
      if (typeof eda !== 'undefined' && eda.sys_ClientUrl && typeof eda.sys_ClientUrl.request === 'function') {
        var r = await eda.sys_ClientUrl.request(STUDIO_BASE + '/api/overview', 'GET');
        if (r && r.ok) return true;
      }
    } catch (_) {}
    try {
      if (typeof fetch === 'function') {
        var res = await fetch(STUDIO_BASE + '/api/overview', { method: 'GET' });
        return Boolean(res && res.ok);
      }
    } catch (_) {}
    return true; // Optimistically allow opening browser if CORS/sandbox blocks fetch probe
  }

  async function _resolveActiveProjectPath() {
    try {
      if (typeof eda === 'undefined' || !eda.dmt_Project) return '';
      var info = await eda.dmt_Project.getCurrentProjectInfo();
      if (!info) return '';
      var candidates = [info.path, info.projectPath, info.dirPath, info.filePath];
      for (var i = 0; i < candidates.length; i++) {
        if (typeof candidates[i] === 'string' && candidates[i].trim()) {
          return candidates[i].trim();
        }
      }
    } catch (_) {}
    return '';
  }

  async function _openUrl(url, title) {
    try {
      if (typeof eda !== 'undefined' && eda.sys_Window && typeof eda.sys_Window.open === 'function') {
        eda.sys_Window.open(url, '_blank');
        return;
      }
    } catch (_) {}
    try {
      if (typeof window !== 'undefined' && typeof window.open === 'function') {
        window.open(url, '_blank');
        return;
      }
    } catch (_) {}
    try {
      if (typeof eda !== 'undefined' && eda.sys_Dialog && typeof eda.sys_Dialog.showInformationMessage === 'function') {
        eda.sys_Dialog.showInformationMessage(
          '请在浏览器中打开以下地址：\n' + url + '\n\n若本地工作台尚未运行，请先双击「PinBridge-一键启动.bat」。',
          title || 'PinBridge Studio'
        );
      }
    } catch (_) {}
  }

  function _notify(msg) {
    try {
      if (typeof eda !== 'undefined' && eda.sys_Message && typeof eda.sys_Message.showToastMessage === 'function') {
        eda.sys_Message.showToastMessage(msg, 'info', 4);
      }
    } catch (_) {}
  }

  function activate() {
    // Ready when user clicks any PinBridge header menu item
  }

  async function openStudioHome() {
    await _checkStudioAlive();
    _notify('正在打开 PinBridge Studio 主工作台...');
    await _openUrl(STUDIO_BASE + '/', 'PinBridge Studio');
  }

  async function inspectCurrentProject() {
    var alive = await _checkStudioAlive();
    if (!alive) {
      _notify('提示：请先双击「PinBridge-一键启动.bat」启动本地服务');
    }
    var projPath = await _resolveActiveProjectPath();
    var target = projPath
      ? STUDIO_BASE + '/?project=' + encodeURIComponent(projPath)
      : STUDIO_BASE + '/';
    _notify(projPath ? '已定位当前工程，正在 PinBridge Studio 中体检...' : '正在打开 PinBridge Studio...');
    await _openUrl(target, 'PinBridge 工程体检');
  }

  async function openFirmwareAudit() {
    var projPath = await _resolveActiveProjectPath();
    var target = STUDIO_BASE + '/?tab=audit' + (projPath ? '&project=' + encodeURIComponent(projPath) : '');
    _notify('正在打开 PinBridge 固件代码反向审计...');
    await _openUrl(target, 'PinBridge 代码反审');
  }

  async function openFlashBringup() {
    var projPath = await _resolveActiveProjectPath();
    var target = STUDIO_BASE + '/?tab=flash' + (projPath ? '&project=' + encodeURIComponent(projPath) : '');
    _notify('正在打开 PinBridge 通电与烧录闭环面板...');
    await _openUrl(target, 'PinBridge 烧录与串口验收');
  }

  async function openReviewReport() {
    var projPath = await _resolveActiveProjectPath();
    if (!projPath) {
      _notify('未能自动定位当前打开的工程，请先在 PinBridge Studio 左侧选择或导入目标工程后再导出 A4 评审报告。');
      await _openUrl(STUDIO_BASE + '/', 'PinBridge Studio — 请选择目标工程');
      return;
    }
    var target = STUDIO_BASE + '/api/report/html?project_path=' + encodeURIComponent(projPath);
    _notify('正在为当前工程生成打样前 A4 软硬评审报告...');
    await _openUrl(target, 'PinBridge 打样前评审报告');
  }

  function showAbout() {
    var text =
      'PinBridge v0.4.0 — 面向嘉立创EDA专业版的神经符号软硬协同 AI Agent\n\n' +
      '• 17 款主流/国产 MCU + 20 项确定性硬规则（防炸板 / Type-C 5.1kΩ / 复位 / CH340 V3 / USB D+/D- / LDO / LED / 电容降额）\n' +
      '• 内置多步 ReAct 自主协同 Agent + AI 深度拓扑审查（4 道防幻觉门禁）+ AI 外设业务驱动合成与反审自愈闭环\n' +
      '• 开放式自然语言改板 ECO + 真机 SCH_Source* 自动改线写回\n' +
      '• 本机串口自动探测 + 一键烧录 + 显式 ACK 校验冒烟日志诊断（任何 [FAIL] 即判失败）\n' +
      '• 14 工具标准 MCP Server + 三文档 SKILL 生态包\n\n' +
      '使用前请先双击「PinBridge-一键启动.bat」启动本地工作台（http://127.0.0.1:8765）。\n' +
      '开源仓库：https://github.com/yxwh11888-xy/PinBridge';
    try {
      if (typeof eda !== 'undefined' && eda.sys_Dialog && typeof eda.sys_Dialog.showInformationMessage === 'function') {
        eda.sys_Dialog.showInformationMessage(text, '关于 PinBridge');
        return;
      }
    } catch (_) {}
    _notify('PinBridge v0.4.0 — https://github.com/yxwh11888-xy/PinBridge');
  }

  return {
    activate: activate,
    openStudioHome: openStudioHome,
    inspectCurrentProject: inspectCurrentProject,
    openFirmwareAudit: openFirmwareAudit,
    openFlashBringup: openFlashBringup,
    openReviewReport: openReviewReport,
    showAbout: showAbout,
  };
});
