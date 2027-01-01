const copy = {
  en: {
    workspace: 'Choose a workspace', local: 'Local workspace', remote: 'Remote workspace',
    localHint: 'Keep your data and tasks on this computer.',
    remoteHint: 'Keep tasks running on your PanWatch server.',
    address: 'PanWatch HTTPS address', open: 'Open workspace',
    liteHint: 'For a workspace on this computer, install PanWatch Full.', downloadFull: 'Get Full',
    full_required: 'Your saved workspace needs PanWatch Full. Your local data has been kept.',
    starting: 'Opening your workspace…', changePort: 'Choose a new port',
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
    localHint: '数据与任务由这台电脑处理。', remoteHint: '在 PanWatch 服务器上持续运行任务。',
    address: 'PanWatch HTTPS 地址', open: '打开工作区',
    liteHint: '如需使用本机工作区，请安装 PanWatch 完整版。', downloadFull: '获取完整版',
    full_required: '此前保存的工作区需要 PanWatch 完整版。本机数据已保留。',
    starting: '正在打开工作区…', changePort: '选择新端口',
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
const modes = document.querySelector('#workspace-modes');
const liteIntro = document.querySelector('#lite-intro');
const liteHelp = document.querySelector('#lite-help');
const liteHint = document.querySelector('#lite-hint');
const downloadFull = document.querySelector('#download-full');
const remoteField = document.querySelector('#remote-field');
const remoteAddress = document.querySelector('#remote-address');
const status = document.querySelector('#workspace-status');
const openButton = document.querySelector('#continue');
const newPort = document.querySelector('#new-port');
const invoke = window.__TAURI__.core.invoke;

let revision = -1;
let modeEdited = false;

function refreshFields() {
  const isRemote = form.elements.mode.value === 'remote';
  remoteField.hidden = !isRemote;
  remoteAddress.required = isRemote;
}

function report(failure) {
  status.hidden = false;
  const resumeLocal = failure.code === 'full_required';
  status.classList.toggle('notice', resumeLocal);
  status.classList.toggle('error', !resumeLocal);
  liteHint.hidden = resumeLocal;
  const message = strings[failure.code] ?? strings.launch_failed;
  status.textContent = failure.message ? `${message} ${failure.message}` : message;
}

function display(view) {
  if (view.revision === revision) return;
  revision = view.revision;
  if (view.selection && !modeEdited) {
    form.elements.mode.value = view.selection.mode;
    remoteAddress.value = view.selection.origin ?? '';
  }
  modes.hidden = !view.supportsLocal;
  liteIntro.hidden = view.supportsLocal;
  liteHelp.hidden = view.supportsLocal;
  if (!view.supportsLocal) form.elements.mode.value = 'remote';
  refreshFields();
  modes.disabled = view.starting;
  remoteAddress.disabled = view.starting;
  openButton.disabled = view.starting;
  downloadFull.disabled = view.starting;
  newPort.hidden = view.failure?.code !== 'port_busy';
  status.classList.remove('error', 'notice');
  liteHint.hidden = false;
  status.hidden = !view.starting && !view.failure;
  if (view.starting) status.textContent = strings.starting;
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

form.addEventListener('change', () => {
  modeEdited = true;
  newPort.hidden = true;
  refreshFields();
});

async function choose(newPortRequested) {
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
