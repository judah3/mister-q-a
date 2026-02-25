import { app, BrowserWindow, ipcMain, Menu, screen, type Rectangle } from "electron";
import { existsSync, readFileSync } from "node:fs";
import path from "node:path";
import { AudioServiceProcess } from "./process/audioService";
import { PythonEngineProcess } from "./process/pythonEngine";

let mainWindow: BrowserWindow | null = null;
let python: PythonEngineProcess | null = null;
let audio: AudioServiceProcess | null = null;
let backendsRunning = false;
let backendStartPromise: Promise<void> | null = null;
let backendStopPromise: Promise<void> | null = null;
let backendLeaseCount = 0;
let restoredWindowWidth: number | null = null;
let restoredMinimumSize: [number, number] | null = null;
let restoredWindowBounds: Rectangle | null = null;

function loadEnvFiles(): void {
  const repoRoot = resolveRepoRoot();
  const candidates = [
    path.join(repoRoot, ".env"),
    path.join(repoRoot, "electron-app", ".env"),
    path.join(process.cwd(), ".env"),
    path.join(process.resourcesPath, "runtime", ".env")
  ];

  for (const filePath of candidates) {
    if (!existsSync(filePath)) {
      continue;
    }
    applyEnvFromFile(filePath);
  }
}

function applyEnvFromFile(filePath: string): void {
  let raw = "";
  try {
    raw = readFileSync(filePath, "utf-8");
  } catch {
    return;
  }
  const lines = raw.split(/\r?\n/);
  for (const line of lines) {
    const trimmed = line.trim();
    if (!trimmed || trimmed.startsWith("#")) {
      continue;
    }
    const eqIndex = trimmed.indexOf("=");
    if (eqIndex <= 0) {
      continue;
    }
    const key = trimmed.slice(0, eqIndex).trim();
    if (!key || process.env[key] !== undefined) {
      continue;
    }
    let value = trimmed.slice(eqIndex + 1).trim();
    if (
      (value.startsWith("\"") && value.endsWith("\"")) ||
      (value.startsWith("'") && value.endsWith("'"))
    ) {
      value = value.slice(1, -1);
    }
    process.env[key] = value;
  }
}

function resolveRepoRoot(): string {
  // Dev main process runs from electron-app/dist-electron.
  return path.resolve(__dirname, "../..");
}

function resolveRuntimeServices(): void {
  const runtimeRoot = path.join(process.resourcesPath, "runtime");
  const repoRoot = resolveRepoRoot();

  python = new PythonEngineProcess({
    workingDir: app.isPackaged ? path.join(runtimeRoot, "python-engine") : path.join(repoRoot, "python-engine")
  });

  audio = new AudioServiceProcess(
    app.isPackaged
      ? {
          executablePath: path.join(runtimeRoot, "audio-service", "AudioCaptureService.exe")
        }
      : {
          projectPath: path.join(repoRoot, "audio-service-csharp", "src", "AudioCaptureService.csproj")
        }
  );
}

function resolveAppIconPath(): string {
  const repoRoot = resolveRepoRoot();
  return app.isPackaged
    ? path.join(process.resourcesPath, "runtime", "juda_logo.png")
    : path.join(repoRoot, "electron-app", "src", "images", "juda_logo.png");
}

function createWindow() {
  mainWindow = new BrowserWindow({
    width: 980,
    height: 980,
    icon: resolveAppIconPath(),
    autoHideMenuBar: true,
    backgroundColor: "#e2e1eb",
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false
    }
  });
  mainWindow.setMenuBarVisibility(false);

  if (process.env.NODE_ENV === "development") {
    if (process.env.DEBUG_ELECTRON === "1") {
      mainWindow.webContents.on("console-message", (_event, level, message, line, sourceId) => {
        // eslint-disable-next-line no-console
        console.log(`[renderer:${level}] ${sourceId}:${line} ${message}`);
      });
      mainWindow.webContents.on("did-fail-load", (_event, errorCode, errorDescription, validatedURL) => {
        // eslint-disable-next-line no-console
        console.error(`[renderer-load-fail] code=${errorCode} url=${validatedURL} error=${errorDescription}`);
      });
      mainWindow.webContents.on("render-process-gone", (_event, details) => {
        // eslint-disable-next-line no-console
        console.error(`[renderer-gone] reason=${details.reason} exitCode=${details.exitCode}`);
      });
    }
    void mainWindow.loadURL("http://localhost:5173");
    if (process.env.OPEN_DEVTOOLS === "1") {
      mainWindow.webContents.openDevTools({ mode: "detach" });
    }
  } else {
    void mainWindow.loadFile(path.resolve(__dirname, "../dist/index.html"));
  }

  audio?.onStatus((status) => {
    mainWindow?.webContents.send("audio:status", status);
  });
}

app.whenReady().then(() => {
  loadEnvFiles();
  resolveRuntimeServices();
  Menu.setApplicationMenu(null);
  createWindow();

  ipcMain.handle("backend:start", async () => {
    if (!python || !audio) {
      throw new Error("Runtime services not initialized");
    }
    backendLeaseCount += 1;
    if (backendsRunning) {
      return;
    }
    if (backendStartPromise) {
      await backendStartPromise;
      return;
    }
    if (backendStopPromise) {
      await backendStopPromise;
    }

    backendStartPromise = (async () => {
      await python.start();
      await audio.start();
      backendsRunning = true;
    })();

    try {
      await backendStartPromise;
    } catch (error) {
      backendsRunning = false;
      backendLeaseCount = Math.max(0, backendLeaseCount - 1);
      try {
        await audio.stop();
      } catch {
        // Ignore cleanup failures after startup failure.
      }
      try {
        await python.stop();
      } catch {
        // Ignore cleanup failures after startup failure.
      }
      throw error;
    } finally {
      backendStartPromise = null;
    }
  });

  ipcMain.handle("backend:stop", async () => {
    if (!python || !audio) {
      return;
    }
    if (backendLeaseCount > 0) {
      backendLeaseCount -= 1;
    }
    if (backendLeaseCount > 0) {
      return;
    }
    if (!backendsRunning && !backendStartPromise) {
      return;
    }
    if (backendStopPromise) {
      await backendStopPromise;
      return;
    }

    backendStopPromise = (async () => {
      if (backendStartPromise) {
        try {
          await backendStartPromise;
        } catch {
          // Continue shutdown after a failed startup attempt.
        }
      }
      await audio.stop();
      await python.stop();
      backendsRunning = false;
      backendLeaseCount = 0;
    })();

    try {
      await backendStopPromise;
    } finally {
      backendStopPromise = null;
    }
  });

  ipcMain.handle("audio:listDevices", async () => {
    if (!audio) {
      return [];
    }
    return audio.listDevices();
  });

  ipcMain.handle("audio:startCapture", async (_event, args: { deviceId: string }) => {
    if (!audio) {
      throw new Error("Audio service not initialized");
    }
    await audio.startCapture(args.deviceId);
  });

  ipcMain.handle("audio:stopCapture", async () => {
    if (!audio) {
      return;
    }
    await audio.stopCapture();
  });

  ipcMain.handle("engine:updateSettings", async (_event, settings) => {
    if (!python) {
      throw new Error("Python engine not initialized");
    }
    await python.sendControl({ type: "update_config", payload: settings });
  });

  ipcMain.handle("window:setAlwaysOnTop", async (_event, args: { enabled: boolean }) => {
    if (!mainWindow) {
      return;
    }
    const enabled = Boolean(args?.enabled);
    mainWindow.setAlwaysOnTop(enabled, "screen-saver");
    if (enabled) {
      mainWindow.show();
      mainWindow.focus();
    }
  });

  ipcMain.handle("window:setAnswersOnlyMode", async (_event, args: { enabled: boolean }) => {
    if (!mainWindow) {
      return;
    }
    const enabled = Boolean(args?.enabled);
    const currentBounds = mainWindow.getBounds();
    const display = screen.getDisplayMatching(currentBounds);
    const maxAllowedWidth = Math.max(360, display.workAreaSize.width - 80);
    const answersOnlyWidth = Math.min(430, maxAllowedWidth);
    const minimumWidth = Math.min(320, answersOnlyWidth);

    if (enabled) {
      if (restoredWindowWidth === null) {
        restoredWindowWidth = currentBounds.width;
      }
      if (restoredWindowBounds === null) {
        restoredWindowBounds = { ...currentBounds };
      }
      if (restoredMinimumSize === null) {
        const [minWidth = 0, minHeight = 0] = mainWindow.getMinimumSize();
        restoredMinimumSize = [minWidth, minHeight];
      }
      const [, priorMinHeight] = restoredMinimumSize;
      mainWindow.setMinimumSize(minimumWidth, priorMinHeight);
      const dockedRightX = display.workArea.x + display.workArea.width - answersOnlyWidth;
      mainWindow.setBounds({
        x: dockedRightX,
        y: display.workArea.y,
        width: answersOnlyWidth,
        height: display.workArea.height
      });
      return;
    }

    const targetWidth = Math.max(restoredWindowWidth ?? 1600, 980);
    restoredWindowWidth = null;
    if (restoredMinimumSize) {
      mainWindow.setMinimumSize(restoredMinimumSize[0], restoredMinimumSize[1]);
      restoredMinimumSize = null;
    }

    const fallbackWidth = Math.min(targetWidth, display.workAreaSize.width);
    const fallbackHeight = Math.min(currentBounds.height, display.workAreaSize.height);
    const fallbackX = Math.min(
      Math.max(currentBounds.x, display.workArea.x),
      display.workArea.x + display.workArea.width - fallbackWidth
    );
    const fallbackY = Math.min(
      Math.max(currentBounds.y, display.workArea.y),
      display.workArea.y + display.workArea.height - fallbackHeight
    );

    if (restoredWindowBounds) {
      const restoreDisplay = screen.getDisplayMatching(restoredWindowBounds);
      const clampedWidth = Math.min(restoredWindowBounds.width, restoreDisplay.workAreaSize.width);
      const clampedHeight = Math.min(restoredWindowBounds.height, restoreDisplay.workAreaSize.height);
      const clampedX = Math.min(
        Math.max(restoredWindowBounds.x, restoreDisplay.workArea.x),
        restoreDisplay.workArea.x + restoreDisplay.workArea.width - clampedWidth
      );
      const clampedY = Math.min(
        Math.max(restoredWindowBounds.y, restoreDisplay.workArea.y),
        restoreDisplay.workArea.y + restoreDisplay.workArea.height - clampedHeight
      );
      mainWindow.setBounds({ x: clampedX, y: clampedY, width: clampedWidth, height: clampedHeight });
      restoredWindowBounds = null;
      return;
    }

    mainWindow.setBounds({ ...currentBounds, x: fallbackX, y: fallbackY, width: fallbackWidth, height: fallbackHeight });
  });

  app.on("activate", () => {
    if (BrowserWindow.getAllWindows().length === 0) {
      createWindow();
    }
  });
});

app.on("window-all-closed", async () => {
  backendLeaseCount = 0;
  if (backendStartPromise) {
    try {
      await backendStartPromise;
    } catch {
      // Continue shutdown path.
    }
  }
  if (audio) {
    await audio.stop();
  }
  if (python) {
    await python.stop();
  }
  backendsRunning = false;
  if (process.platform !== "darwin") {
    app.quit();
  }
});
