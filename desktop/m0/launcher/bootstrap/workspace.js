const copy = {
  en: {
    workspace: 'Choose a workspace', local: 'This computer', remote: 'Remote server',
    localHint: 'Keep data here. Tasks pause when you quit.',
    remoteHint: 'Your server runs tasks even when this computer is off.',
    address: 'PanWatch HTTPS address', open: 'Open workspace',
    liteHint: 'Want to run PanWatch locally?', downloadFull: 'Get Full',
    full_required: 'Your saved workspace needs PanWatch Full. Your local data has been kept.',
    starting: 'Opening local workspace…', connecting: 'Connecting to your server…', changePort: 'Choose a new port',
    invalid_https: 'Enter the HTTPS address of your PanWatch server, without a path or login details.',
    port_busy: 'The workspace port is already in use. Free it or choose a new port. Local MCP clients will need the new address.',
    remote_unavailable: 'The remote PanWatch server is unavailable or incompatible. Check the address and try again.',
    settings_invalid: 'Workspace settings could not be read. The settings file and business data were kept.',
    settings_write_failed: 'PanWatch could not save the workspace. Check access to Application Support and try again.',
    backend_stopped: 'The workspace service stopped. Reopen the workspace to try again.',
    start_timeout: 'The workspace took too long to start. Try again.',
    launch_failed: 'PanWatch could not open the workspace. Try again.',
  },
  zh: {
    workspace: '选择工作区', local: '使用本机', remote: '连接远端',
    localHint: '数据保存在本机，\n退出应用后任务暂停。', remoteHint: '任务由服务器执行，\n电脑关机后仍可继续。',
    address: 'PanWatch HTTPS 地址', open: '打开工作区',
    liteHint: '需要在本机运行？', downloadFull: '获取完整版',
    full_required: '此前保存的工作区需要 PanWatch 完整版。本机数据已保留。',
    starting: '正在打开本机工作区…', connecting: '正在连接远端服务器…', changePort: '选择新端口',
    invalid_https: '填写 PanWatch 服务器的 HTTPS 地址，无需输入路径或登录凭据。',
    port_busy: '工作区端口已被占用。可释放该端口或选择新端口。本机 MCP 客户端需要更新地址。',
    remote_unavailable: '无法连接远端 PanWatch 或服务版本不兼容。检查地址后重试。',
    settings_invalid: '无法读取工作区设置。设置文件和业务数据已保留。',
    settings_write_failed: '无法保存工作区。请检查应用支持目录的访问权限后重试。',
    backend_stopped: '工作区服务已停止。可以重新打开工作区。',
    start_timeout: '启动工作区超时。请重试。',
    launch_failed: '无法打开工作区。请重试。',
  },
};

const language = navigator.language.toLowerCase().startsWith('zh') ? 'zh' : 'en';
const strings = copy[language];
document.documentElement.lang = language === 'zh' ? 'zh-CN' : 'en';
for (const element of document.querySelectorAll('[data-copy]')) {
  element.textContent = strings[element.dataset.copy];
}

const form = document.querySelector('#workspace-form');
const opening = document.querySelector('#opening');
const edition = document.querySelector('#edition');
const modes = document.querySelector('#workspace-modes');
const liteIntro = document.querySelector('#lite-intro');
const liteHelp = document.querySelector('#lite-help');
const liteHint = document.querySelector('#lite-hint');
const downloadFull = document.querySelector('#download-full');
const remoteField = document.querySelector('#remote-field');
const remoteAddress = document.querySelector('#remote-address');
const status = document.querySelector('#workspace-status');
const newPort = document.querySelector('#new-port');
const invoke = window.__TAURI__.core.invoke;

let revision = -1;
let modeEdited = false;

function refreshFields() {
  const isRemote = form.elements.mode.value === 'remote';
  remoteField.hidden = !isRemote;
  remoteAddress.disabled = !isRemote;
  remoteAddress.required = isRemote;
}

function setOpening(active) {
  opening.textContent = form.elements.mode.value === 'remote' ? strings.connecting : strings.starting;
  opening.hidden = !active;
  form.hidden = active;
}

function report(failure) {
  setOpening(false);
  status.hidden = false;
  const resumeLocal = failure.code === 'full_required';
  status.classList.toggle('notice', resumeLocal);
  status.classList.toggle('error', !resumeLocal);
  liteHint.hidden = resumeLocal;
  const message = strings[failure.code] ?? strings.launch_failed;
  status.textContent = failure.message ? `${message} ${failure.message}` : message;
  if (failure.code === 'invalid_https') {
    remoteAddress.setAttribute('aria-invalid', 'true');
    remoteAddress.focus();
  }
}

function display(view) {
  if (view.revision <= revision) return;
  revision = view.revision;
  if (view.selection && !modeEdited) {
    form.elements.mode.value = view.selection.mode;
    remoteAddress.value = view.selection.origin ?? '';
  }
  modes.hidden = !view.supportsLocal;
  edition.hidden = view.supportsLocal;
  liteIntro.hidden = view.supportsLocal;
  liteHelp.hidden = view.supportsLocal;
  if (!view.supportsLocal) form.elements.mode.value = 'remote';
  refreshFields();
  setOpening(view.starting);
  newPort.hidden = view.failure?.code !== 'port_busy';
  status.classList.remove('error', 'notice');
  liteHint.hidden = false;
  status.hidden = !view.failure;
  if (view.failure) report(view.failure);
}

async function poll() {
  try {
    display(await invoke('workspace_status'));
  } catch {
    report({code: 'launch_failed'});
  }
  setTimeout(poll, 450);
}

form.addEventListener('input', () => {
  modeEdited = true;
  newPort.hidden = true;
  if (!status.classList.contains('notice')) status.hidden = true;
  remoteAddress.removeAttribute('aria-invalid');
  refreshFields();
});

async function choose(newPortRequested) {
  if (form.hidden) return;
  setOpening(true);
  try {
    await invoke('choose_workspace', {
      mode: form.elements.mode.value,
      remote: remoteAddress.value,
      newPort: newPortRequested,
    });
    modeEdited = false;
    display(await invoke('workspace_status'));
  } catch (error) {
    report({code: String(error)});
  }
}

form.addEventListener('submit', (event) => {
  event.preventDefault();
  void choose(false);
});
newPort.addEventListener('click', () => void choose(true));
downloadFull.addEventListener('click', async () => {
  try {
    await invoke('open_full_download');
  } catch {
    report({code: 'launch_failed'});
  }
});
void poll();
