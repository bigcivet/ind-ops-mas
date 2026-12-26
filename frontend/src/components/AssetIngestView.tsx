import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import {
  Activity,
  AlertTriangle,
  ArrowRight,
  BookOpen,
  Check,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Copy,
  Cpu,
  Eye,
  EyeOff,
  Factory,
  KeyRound,
  Loader2,
  Lock,
  Pencil,
  Plus,
  Radio,
  RefreshCw,
  RotateCw,
  Search,
  Send,
  SlidersHorizontal,
  Trash2,
  Wifi,
  X,
} from "lucide-react";
import { toast } from "sonner";
import { ApiClientError, apiClient, isAbortError } from "../api/client";
import {
  ASSET_PAGE_SIZE,
  buildLineSummaries,
  filterDevices,
  filterLinesByQuery,
  getLineTotalStats,
  paginateItems,
  reconcileSelectedLineFilter,
  resolveSelectedLineAfterDeletion,
  sortLinesAlertFirst,
  type DeviceStatusFilter,
  type LineSummaryItem,
} from "../lib/lineDeviceLayout";
import { APPLE_EASE, APPLE_SPRING, appleStaggerDelay } from "../lib/motion";
import { validateClientMetricKey } from "../lib/thingModel";
import { cn, formatShortTime } from "../lib/utils";
import type {
  DeviceConnectionResponse,
  DeviceItem,
  DeviceProtocol,
  DeviceStatus,
  HttpTelemetryIngestResponse,
  IngestStatusResponse,
  ProductionLineItem,
  UserRole,
} from "../types/api";
import { AppleSurface } from "./fx/AppleSurface";
import { NumberTicker } from "./fx/NumberTicker";
import { RippleButton } from "./fx/RippleButton";
import { Badge } from "./ui/badge";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "./ui/dialog";
import { Skeleton } from "./ui/skeleton";
import { SmartLineSelector } from "./ui/SmartLineSelector";
import { Switch } from "./ui/switch";
import { ThingModelModal } from "./ThingModelModal";

interface AssetIngestViewProps {
  userRole: UserRole;
  initialMetricsDeviceId?: string | null;
  initialMetricsSeq?: number;
  onClearInitialMetricsDevice?: () => void;
  onJumpToMonitor: (lineId?: string, deviceId?: string) => void;
  onJumpToKnowledge?: (deviceId: string) => void;
}

const LINE_ID_RE = /^[a-z0-9][a-z0-9_-]{1,31}$/;
const DEVICE_ID_RE = /^[a-z0-9][a-z0-9_-]{1,63}$/;
const MQTT_TOPIC_RE = /^[a-zA-Z0-9/_.-]{1,256}$/;

const DEVICE_TYPE_PRESETS = [
  { value: "cnc_machine", label: "CNC 数控加工中心" },
  { value: "hydraulic_pump", label: "高压液压泵" },
  { value: "induction_motor", label: "变频感应电机" },
  { value: "air_compressor", label: "螺杆空气压缩机" },
  { value: "welding_robot", label: "焊接机械臂" },
  { value: "conveyor_drive", label: "输送带驱动" },
  { value: "vibration_sensor", label: "外部振动传感器" },
  { value: "temperature_sensor", label: "外部温控传感节点" },
];

const STATUS_DOT: Record<DeviceStatus, { label: string; dot: string }> = {
  running: { label: "运行中", dot: "bg-emerald-500/90" },
  idle: { label: "待机", dot: "bg-zinc-400/75" },
  warning: { label: "预警", dot: "bg-amber-400/90" },
  fault: { label: "故障", dot: "bg-rose-400/95" },
  maintenance: { label: "维护中", dot: "bg-sky-400/90" },
  offline: { label: "离线", dot: "bg-zinc-500/75" },
};

function getOwn<T>(map: Record<string, T>, key: string): T | undefined {
  return Object.prototype.hasOwnProperty.call(map, key) ? map[key] : undefined;
}

function parseOptionalNumber(raw: string): number | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  const parsed = Number(trimmed);
  return Number.isFinite(parsed) ? parsed : Number.NaN;
}

export function AssetIngestView({
  userRole,
  initialMetricsDeviceId,
  initialMetricsSeq,
  onClearInitialMetricsDevice,
  onJumpToMonitor,
  onJumpToKnowledge,
}: AssetIngestViewProps) {
  const prefersReduced = useReducedMotion();
  const canWrite = userRole === "admin" || userRole === "operator";
  const canDelete = userRole === "admin";
  const canEditThresholds = userRole === "admin";

  const [ingestStatus, setIngestStatus] = useState<IngestStatusResponse | null>(null);
  const [lines, setLines] = useState<ProductionLineItem[]>([]);
  const [devices, setDevices] = useState<DeviceItem[]>([]);
  const [loading, setLoading] = useState<boolean>(true);
  const [refreshing, setRefreshing] = useState<boolean>(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const [selectedLineFilter, setSelectedLineFilter] = useState<string>("all");
  const [lineSearchQuery, setLineSearchQuery] = useState<string>("");
  const [deviceSearchQuery, setDeviceSearchQuery] = useState<string>("");
  const [protocolFilter, setProtocolFilter] = useState<"all" | DeviceProtocol>("all");
  const [statusFilter, setStatusFilter] = useState<DeviceStatusFilter>("all");
  const [currentPage, setCurrentPage] = useState<number>(1);

  // Create Line Dialog State
  const [createLineOpen, setCreateLineOpen] = useState<boolean>(false);
  const [newLineId, setNewLineId] = useState<string>("");
  const [newLineName, setNewLineName] = useState<string>("");
  const [newLineLocation, setNewLineLocation] = useState<string>("");
  const [newLineDesc, setNewLineDesc] = useState<string>("");
  const [savingLine, setSavingLine] = useState<boolean>(false);

  // Delete Line Confirm State
  const [deleteLineTarget, setDeleteLineTarget] = useState<ProductionLineItem | null>(null);
  const [deletingLine, setDeletingLine] = useState<boolean>(false);

  // Create / Edit Device Dialog State
  const [deviceModalMode, setDeviceModalMode] = useState<"create" | "edit" | null>(null);
  const [editingDevice, setEditingDevice] = useState<DeviceItem | null>(null);
  const [devIdInput, setDevIdInput] = useState<string>("");
  const [devNameInput, setDevNameInput] = useState<string>("");
  const [devTypeInput, setDevTypeInput] = useState<string>("vibration_sensor");
  const [devLineInput, setDevLineInput] = useState<string>("");
  const [devProtocolInput, setDevProtocolInput] = useState<DeviceProtocol>("http");
  const [devSimInput, setDevSimInput] = useState<boolean>(false);
  const [devAdvancedOpen, setDevAdvancedOpen] = useState<boolean>(false);
  const [devTopicInput, setDevTopicInput] = useState<string>("");
  const [devTempInput, setDevTempInput] = useState<string>("");
  const [devVibInput, setDevVibInput] = useState<string>("");
  const [devCurrInput, setDevCurrInput] = useState<string>("");
  const [devRpmMinInput, setDevRpmMinInput] = useState<string>("");
  const [devRpmMaxInput, setDevRpmMaxInput] = useState<string>("");
  const [savingDevice, setSavingDevice] = useState<boolean>(false);

  // Recently created device highlight banner (1-click open connection modal)
  const [justCreatedConn, setJustCreatedConn] = useState<{
    device: DeviceItem;
    connection: DeviceConnectionResponse;
  } | null>(null);

  // Delete Device Confirm State
  const [deleteDeviceTarget, setDeleteDeviceTarget] = useState<DeviceItem | null>(null);
  const [deletingDevice, setDeletingDevice] = useState<boolean>(false);

  // Connection Credentials & Live HTTP Test Dialog State
  const [connModalOpen, setConnModalOpen] = useState<boolean>(false);
  const [connLoading, setConnLoading] = useState<boolean>(false);
  const [connData, setConnData] = useState<DeviceConnectionResponse | null>(null);
  const [connDeviceName, setConnDeviceName] = useState<string>("");
  const [showToken, setShowToken] = useState<boolean>(false);
  const [rotatingToken, setRotatingToken] = useState<boolean>(false);
  const [snippetTab, setSnippetTab] = useState<"curl" | "python" | "mqtt">("curl");
  const [copiedKey, setCopiedKey] = useState<string | null>(null);

  // Live HTTP push form state
  const [testTemp, setTestTemp] = useState<string>("68.5");
  const [testVib, setTestVib] = useState<string>("3.4");
  const [testCurr, setTestCurr] = useState<string>("26.2");
  const [testRpm, setTestRpm] = useState<string>("2800");
  const [testExtraFields, setTestExtraFields] = useState<
    Array<{ id: number; key: string; value: string }>
  >([]);
  const [lastSentExtraCount, setLastSentExtraCount] = useState<number>(0);
  const [sendingTest, setSendingTest] = useState<boolean>(false);
  const [testReceipt, setTestReceipt] = useState<HttpTelemetryIngestResponse | null>(null);
  const [testError, setTestError] = useState<string | null>(null);

  // Thing-Model Metrics Sheet State
  const [metricsModalDevice, setMetricsModalDevice] = useState<{
    device_id: string;
    name: string;
    line_id?: string;
  } | null>(null);

  const extraRowSeqRef = useRef<number>(1);
  const handledMetricsSeqRef = useRef<number>(0);

  const mountedRef = useRef<boolean>(true);
  const canWriteRef = useRef<boolean>(canWrite);
  const canDeleteRef = useRef<boolean>(canDelete);
  const canEditThresholdsRef = useRef<boolean>(canEditThresholds);
  const loadAbortRef = useRef<AbortController | null>(null);
  const connAbortRef = useRef<AbortController | null>(null);
  const connActiveDeviceIdRef = useRef<string | null>(null);
  const copyTimerRef = useRef<number | null>(null);

  useEffect(() => {
    canWriteRef.current = canWrite;
    canDeleteRef.current = canDelete;
    canEditThresholdsRef.current = canEditThresholds;
  }, [canDelete, canEditThresholds, canWrite]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      loadAbortRef.current?.abort();
      connAbortRef.current?.abort();
      connActiveDeviceIdRef.current = null;
      if (copyTimerRef.current !== null) window.clearTimeout(copyTimerRef.current);
    };
  }, []);

  // Guard open write/delete modals & cached tokens if role downgrades at runtime
  useEffect(() => {
    if (!canDelete) {
      setDeleteLineTarget(null);
      setDeleteDeviceTarget(null);
    }
    if (!canWrite) {
      setCreateLineOpen(false);
      setDeviceModalMode(null);
      setEditingDevice(null);
      setJustCreatedConn(null);
      connAbortRef.current?.abort();
      connAbortRef.current = null;
      connActiveDeviceIdRef.current = null;
      setConnModalOpen(false);
      setConnData(null);
      setShowToken(false);
    }
  }, [canDelete, canWrite]);

  // Reconcile devLineInput if the selected line is deleted while the device modal is open
  useEffect(() => {
    if (deviceModalMode === null) return;
    if (lines.length === 0) {
      if (devLineInput !== "") setDevLineInput("");
      return;
    }
    if (!lines.some((line) => line.line_id === devLineInput)) {
      setDevLineInput(lines[0].line_id);
    }
  }, [devLineInput, deviceModalMode, lines]);

  const loadAll = useCallback(async (manual = false) => {
    loadAbortRef.current?.abort();
    const controller = new AbortController();
    loadAbortRef.current = controller;

    if (manual) setRefreshing(true);
    else setLoading(true);
    setErrorMsg(null);
    try {
      const [statusRes, linesRes, devRes] = await Promise.all([
        apiClient.getIngestStatus({ signal: controller.signal }),
        apiClient.listLines({ signal: controller.signal }),
        apiClient.listDevices({ signal: controller.signal }),
      ]);
      if (controller.signal.aborted) return;
      setIngestStatus(statusRes);
      setLines(linesRes.lines);
      setDevices(devRes.devices);
      if (manual) {
        toast.success(
          `已同步 ${linesRes.lines.length} 条产线与 ${devRes.devices.length} 台设备`,
        );
      }
    } catch (err) {
      if (controller.signal.aborted || isAbortError(err)) return;
      const msg =
        err instanceof ApiClientError
          ? `[${err.errorCode}] ${err.message}`
          : err instanceof Error
            ? err.message
            : "加载设备接入数据失败";
      setErrorMsg(msg);
      if (manual) toast.error(msg);
    } finally {
      if (loadAbortRef.current === controller) {
        loadAbortRef.current = null;
      }
      if (!controller.signal.aborted) {
        setLoading(false);
        setRefreshing(false);
      }
    }
  }, []);

  useEffect(() => {
    void loadAll(false);
  }, [loadAll]);

  // Auto-open Thing Model Modal when jumping from DashboardView
  useEffect(() => {
    if (!initialMetricsDeviceId || !initialMetricsSeq) return;
    if (handledMetricsSeqRef.current === initialMetricsSeq) return;
    handledMetricsSeqRef.current = initialMetricsSeq;
    const matched = devices.find((d) => d.device_id === initialMetricsDeviceId);
    setMetricsModalDevice(
      matched
        ? { device_id: matched.device_id, name: matched.name, line_id: matched.line_id }
        : { device_id: initialMetricsDeviceId, name: initialMetricsDeviceId },
    );
    onClearInitialMetricsDevice?.();
  }, [devices, initialMetricsDeviceId, initialMetricsSeq, onClearInitialMetricsDevice]);

  // Keep modal device display name synced once devices list arrives
  useEffect(() => {
    if (!metricsModalDevice) return;
    const matched = devices.find((d) => d.device_id === metricsModalDevice.device_id);
    if (
      matched &&
      (matched.name !== metricsModalDevice.name ||
        matched.line_id !== metricsModalDevice.line_id)
    ) {
      setMetricsModalDevice({
        device_id: matched.device_id,
        name: matched.name,
        line_id: matched.line_id,
      });
    }
  }, [devices, metricsModalDevice]);

  // Silent background polling (3.5s) for live unified ingest telemetry counters
  useEffect(() => {
    let disposed = false;
    let inFlight = false;
    let activeController: AbortController | null = null;

    const pollStatus = async () => {
      if (
        disposed ||
        inFlight ||
        (typeof document !== "undefined" && document.visibilityState !== "visible")
      ) {
        return;
      }
      inFlight = true;
      const controller = new AbortController();
      activeController = controller;
      try {
        const [statusRes, linesRes, devRes] = await Promise.all([
          apiClient.getIngestStatus({ signal: controller.signal }),
          apiClient.listLines({ signal: controller.signal }),
          apiClient.listDevices({ signal: controller.signal }),
        ]);
        if (disposed || controller.signal.aborted) return;
        setIngestStatus(statusRes);
        setLines(linesRes.lines);
        setDevices(devRes.devices);
      } catch (err) {
        if (!isAbortError(err)) {
          // Keep existing snapshot silently
        }
      } finally {
        if (activeController === controller) {
          activeController = null;
          inFlight = false;
        }
      }
    };

    const timerId = window.setInterval(() => {
      void pollStatus();
    }, 3500);

    const handleVisibility = () => {
      if (document.visibilityState === "hidden") {
        activeController?.abort();
        activeController = null;
        inFlight = false;
      } else if (document.visibilityState === "visible") {
        void pollStatus();
      }
    };
    document.addEventListener("visibilitychange", handleVisibility);

    return () => {
      disposed = true;
      window.clearInterval(timerId);
      document.removeEventListener("visibilitychange", handleVisibility);
      activeController?.abort();
      activeController = null;
      inFlight = false;
    };
  }, []);

  const lineSummaries = useMemo(
    () => buildLineSummaries(lines, devices),
    [devices, lines],
  );

  const sortedLines = useMemo(
    () => sortLinesAlertFirst(lineSummaries),
    [lineSummaries],
  );

  const filteredSidebarLines = useMemo(
    () => filterLinesByQuery(sortedLines, lineSearchQuery),
    [lineSearchQuery, sortedLines],
  );

  const lineTotals = useMemo(
    () => getLineTotalStats(lineSummaries, devices),
    [devices, lineSummaries],
  );

  const lineNameById = useMemo(() => {
    const map = new Map<string, string>();
    for (const line of lineSummaries) {
      map.set(line.line_id, line.name);
    }
    return map;
  }, [lineSummaries]);

  const selectedLineSummary = useMemo(
    () => lineSummaries.find((line) => line.line_id === selectedLineFilter) ?? null,
    [lineSummaries, selectedLineFilter],
  );

  // Reconcile selectedLineFilter if active line disappears after background refresh
  useEffect(() => {
    if (lines.length === 0) return;
    setSelectedLineFilter((prev) => reconcileSelectedLineFilter(prev, lines));
  }, [lines]);

  const filteredDevices = useMemo(
    () =>
      filterDevices({
        devices,
        lineFilter: selectedLineFilter,
        protocolFilter,
        statusFilter,
        query: deviceSearchQuery,
        lineNameById,
      }),
    [
      deviceSearchQuery,
      devices,
      lineNameById,
      protocolFilter,
      selectedLineFilter,
      statusFilter,
    ],
  );

  const paginatedDevices = useMemo(
    () => paginateItems(filteredDevices, currentPage, ASSET_PAGE_SIZE),
    [currentPage, filteredDevices],
  );

  // Automatically clamp page index whenever filtered count shrinks
  useEffect(() => {
    if (paginatedDevices.page !== currentPage) {
      setCurrentPage(paginatedDevices.page);
    }
  }, [currentPage, paginatedDevices.page]);

  const hasDeviceFilters =
    protocolFilter !== "all" ||
    statusFilter !== "all" ||
    deviceSearchQuery.trim().length > 0;

  const requestDeleteLineFromSummary = useCallback(
    (summary: LineSummaryItem) => {
      if (!canDeleteRef.current) return;
      const target: ProductionLineItem = summary.raw ?? {
        line_id: summary.line_id,
        name: summary.name,
        description: summary.description,
        location: summary.location,
        created_at: "",
        device_count: summary.device_count,
        online_count: summary.online_count,
        alert_count: summary.alert_count,
        fault_count: summary.fault_count,
      };
      setDeleteLineTarget(target);
    },
    [],
  );

  const copyText = async (key: string, value: string, label: string) => {
    try {
      await navigator.clipboard.writeText(value);
      setCopiedKey(key);
      toast.success(`已复制 ${label}`);
      if (copyTimerRef.current !== null) window.clearTimeout(copyTimerRef.current);
      copyTimerRef.current = window.setTimeout(() => {
        setCopiedKey((prev) => (prev === key ? null : prev));
        copyTimerRef.current = null;
      }, 1600);
    } catch {
      toast.error("复制失败，请手动选中文本复制");
    }
  };

  // --- Create Line ---
  const openCreateLineModal = () => {
    if (!canWriteRef.current) return;
    setNewLineId("");
    setNewLineName("");
    setNewLineLocation("");
    setNewLineDesc("");
    setCreateLineOpen(true);
  };

  const handleCreateLine = async () => {
    if (!canWriteRef.current || savingLine) return;
    const cleanId = newLineId.trim().toLowerCase();
    const cleanName = newLineName.trim();
    if (!LINE_ID_RE.test(cleanId)) {
      toast.warning("产线编号需 2-32 位，仅支持小写字母、数字、连字符或下划线（如 line-c）。");
      return;
    }
    if (!cleanName) {
      toast.warning("请填写产线名称。");
      return;
    }

    setSavingLine(true);
    try {
      const created = await apiClient.createLine({
        line_id: cleanId,
        name: cleanName,
        location: newLineLocation.trim(),
        description: newLineDesc.trim(),
      });
      if (!mountedRef.current) return;
      toast.success(`已创建产线 ${created.line_id}`, {
        description: created.name,
      });
      setCreateLineOpen(false);
      await loadAll(false);
    } catch (err) {
      if (!mountedRef.current) return;
      if (err instanceof ApiClientError) {
        toast.error(`[${err.errorCode}] ${err.message}`);
      } else {
        toast.error("创建产线失败");
      }
    } finally {
      if (mountedRef.current) setSavingLine(false);
    }
  };

  const handleDeleteLine = async () => {
    if (!canDeleteRef.current || !deleteLineTarget || deletingLine) return;
    const deletedLineId = deleteLineTarget.line_id;
    setDeletingLine(true);
    try {
      await apiClient.deleteLine(deletedLineId);
      if (!mountedRef.current) return;
      toast.success(`已删除产线 ${deletedLineId}`);
      setSelectedLineFilter((prev) =>
        resolveSelectedLineAfterDeletion(prev, deletedLineId),
      );
      setCurrentPage(1);
      setDeleteLineTarget(null);
      await loadAll(false);
    } catch (err) {
      if (!mountedRef.current) return;
      if (err instanceof ApiClientError && err.status === 409) {
        toast.warning("无法删除非空产线", {
          description: err.message,
        });
      } else if (err instanceof ApiClientError) {
        toast.error(`[${err.errorCode}] ${err.message}`);
      } else {
        toast.error("删除产线失败");
      }
    } finally {
      if (mountedRef.current) setDeletingLine(false);
    }
  };

  // --- Create / Edit Device ---
  const openCreateDeviceModal = (preferredLineId?: string) => {
    if (!canWriteRef.current) return;
    setEditingDevice(null);
    setDevIdInput("");
    setDevNameInput("");
    setDevTypeInput("vibration_sensor");
    const defaultLine =
      preferredLineId && preferredLineId !== "all"
        ? preferredLineId
        : selectedLineFilter !== "all"
          ? selectedLineFilter
          : lines[0]?.line_id ?? "line-a";
    setDevLineInput(defaultLine);
    setDevProtocolInput("http");
    setDevSimInput(false);
    setDevAdvancedOpen(false);
    setDevTopicInput("");
    setDevTempInput("");
    setDevVibInput("");
    setDevCurrInput("");
    setDevRpmMinInput("");
    setDevRpmMaxInput("");
    setDeviceModalMode("create");
  };

  const openEditDeviceModal = (dev: DeviceItem) => {
    if (!canWriteRef.current) return;
    setEditingDevice(dev);
    setDevIdInput(dev.device_id);
    setDevNameInput(dev.name);
    setDevTypeInput(dev.device_type);
    setDevLineInput(dev.line_id);
    setDevProtocolInput(dev.protocol);
    setDevSimInput(dev.simulator_enabled);
    setDevAdvancedOpen(false);
    setDevTopicInput(dev.mqtt_topic ?? "");
    setDevTempInput(String(dev.temp_threshold));
    setDevVibInput(String(dev.vibration_threshold));
    setDevCurrInput(String(dev.current_threshold));
    setDevRpmMinInput(
      dev.rpm_min_threshold !== null && dev.rpm_min_threshold !== undefined
        ? String(dev.rpm_min_threshold)
        : "",
    );
    setDevRpmMaxInput(
      dev.rpm_max_threshold !== null && dev.rpm_max_threshold !== undefined
        ? String(dev.rpm_max_threshold)
        : "",
    );
    setDeviceModalMode("edit");
  };

  const handleSaveDevice = async () => {
    if (!canWriteRef.current || savingDevice || !deviceModalMode) return;
    const cleanId = devIdInput.trim().toLowerCase();
    const cleanName = devNameInput.trim();
    const cleanType = devTypeInput.trim();
    const cleanLine = devLineInput.trim();
    const cleanTopic = devTopicInput.trim();

    if (deviceModalMode === "create" && !DEVICE_ID_RE.test(cleanId)) {
      toast.warning(
        "设备编号需 2-64 位，仅支持小写字母、数字、连字符或下划线（如 sensor-custom-01）。",
      );
      return;
    }
    if (!cleanName) {
      toast.warning("请填写设备名称。");
      return;
    }
    if (!cleanType) {
      toast.warning("请填写设备类型。");
      return;
    }
    if (!cleanLine) {
      toast.warning("请选择所属产线。");
      return;
    }
    if (cleanTopic) {
      if (cleanTopic.includes("+") || cleanTopic.includes("#")) {
        toast.warning("MQTT Topic 不允许包含通配符 '+' 或 '#'。");
        return;
      }
      if (!MQTT_TOPIC_RE.test(cleanTopic)) {
        toast.warning("MQTT Topic 格式不合法。");
        return;
      }
    }

    let tempVal: number | null = null;
    let vibVal: number | null = null;
    let currVal: number | null = null;
    let rpmMinVal: number | null = null;
    let rpmMaxVal: number | null = null;

    const allowThresholds = canEditThresholds && canEditThresholdsRef.current;
    if (allowThresholds) {
      tempVal = parseOptionalNumber(devTempInput);
      vibVal = parseOptionalNumber(devVibInput);
      currVal = parseOptionalNumber(devCurrInput);
      rpmMinVal = parseOptionalNumber(devRpmMinInput);
      rpmMaxVal = parseOptionalNumber(devRpmMaxInput);

      if (
        [tempVal, vibVal, currVal, rpmMinVal, rpmMaxVal].some(
          (v) => v !== null && Number.isNaN(v),
        )
      ) {
        toast.warning("告警阈值必须为合法数字。");
        return;
      }
      if (rpmMinVal !== null && rpmMaxVal !== null && rpmMinVal >= rpmMaxVal) {
        toast.warning("转速下限必须严格小于转速上限。");
        return;
      }
    }

    setSavingDevice(true);
    try {
      if (deviceModalMode === "create") {
        const res = await apiClient.createDevice({
          device_id: cleanId,
          name: cleanName,
          device_type: cleanType,
          line_id: cleanLine,
          protocol: devProtocolInput,
          simulator_enabled: devSimInput,
          mqtt_topic: cleanTopic || null,
          ...(allowThresholds
            ? {
                temp_threshold: tempVal,
                vibration_threshold: vibVal,
                current_threshold: currVal,
                rpm_min_threshold: rpmMinVal,
                rpm_max_threshold: rpmMaxVal,
              }
            : {}),
        });
        if (!mountedRef.current) return;
        setDeviceModalMode(null);
        setJustCreatedConn({ device: res.device, connection: res.connection });
        toast.success(`设备 ${res.device.device_id} 已注册接入`, {
          description: "已自动签发专属 X-Device-Token，可立即打开接入凭证测试发数。",
        });
        await loadAll(false);
      } else if (editingDevice) {
        const originalTopic = (editingDevice.mqtt_topic ?? "").trim();
        const topicChanged = cleanTopic !== originalTopic;
        const updated = await apiClient.updateDevice(editingDevice.device_id, {
          name: cleanName,
          device_type: cleanType,
          line_id: cleanLine,
          protocol: devProtocolInput,
          simulator_enabled: devSimInput,
          ...(topicChanged && cleanTopic ? { mqtt_topic: cleanTopic } : {}),
          ...(allowThresholds
            ? {
                temp_threshold: tempVal ?? undefined,
                vibration_threshold: vibVal ?? undefined,
                current_threshold: currVal ?? undefined,
                rpm_min_threshold: rpmMinVal,
                rpm_max_threshold: rpmMaxVal,
              }
            : {}),
        });
        if (!mountedRef.current) return;
        setDeviceModalMode(null);
        toast.success(`已更新设备 ${updated.device_id} 配置`);
        await loadAll(false);
      }
    } catch (err) {
      if (!mountedRef.current) return;
      if (err instanceof ApiClientError) {
        toast.error(`[${err.errorCode}] ${err.message}`);
      } else {
        toast.error(deviceModalMode === "create" ? "添加设备失败" : "更新设备失败");
      }
    } finally {
      if (mountedRef.current) setSavingDevice(false);
    }
  };

  const handleDeleteDevice = async () => {
    if (!canDeleteRef.current || !deleteDeviceTarget || deletingDevice) return;
    const deletedId = deleteDeviceTarget.device_id;
    setDeletingDevice(true);
    try {
      await apiClient.deleteDevice(deletedId);
      if (!mountedRef.current) return;
      toast.success(`已删除设备 ${deletedId}`);
      setJustCreatedConn((prev) =>
        prev?.device.device_id === deletedId ? null : prev,
      );
      setDeleteDeviceTarget(null);
      await loadAll(false);
    } catch (err) {
      if (!mountedRef.current) return;
      if (err instanceof ApiClientError) {
        toast.error(`[${err.errorCode}] ${err.message}`);
      } else {
        toast.error("删除设备失败");
      }
    } finally {
      if (mountedRef.current) setDeletingDevice(false);
    }
  };

  // --- Connection Credentials & Live HTTP Test Dialog ---
  const closeConnectionModal = useCallback(() => {
    connAbortRef.current?.abort();
    connAbortRef.current = null;
    connActiveDeviceIdRef.current = null;
    setConnModalOpen(false);
    setShowToken(false);
    setConnData(null);
    setConnLoading(false);
  }, []);

  const openConnectionModal = async (
    device: DeviceItem,
    preloaded?: DeviceConnectionResponse,
  ) => {
    if (!canWriteRef.current) return;
    connAbortRef.current?.abort();
    connAbortRef.current = null;
    connActiveDeviceIdRef.current = device.device_id;
    setConnDeviceName(device.name);
    setShowToken(false);
    setTestReceipt(null);
    setTestError(null);
    setSnippetTab(device.protocol === "mqtt" ? "mqtt" : "curl");
    setTestTemp("68.5");
    setTestVib("3.4");
    setTestCurr("26.2");
    setTestRpm("2800");
    setTestExtraFields([]);
    setLastSentExtraCount(0);
    setConnModalOpen(true);

    if (preloaded) {
      setConnData(preloaded);
      setConnLoading(false);
      return;
    }

    const controller = new AbortController();
    connAbortRef.current = controller;
    setConnData(null);
    setConnLoading(true);
    try {
      const res = await apiClient.getDeviceConnection(device.device_id, {
        signal: controller.signal,
      });
      if (
        !controller.signal.aborted &&
        connActiveDeviceIdRef.current === device.device_id
      ) {
        setConnData(res);
      }
    } catch (err) {
      if (controller.signal.aborted || isAbortError(err)) return;
      const msg =
        err instanceof ApiClientError
          ? `[${err.errorCode}] ${err.message}`
          : "获取设备接入凭证失败";
      toast.error(msg);
      closeConnectionModal();
    } finally {
      if (connAbortRef.current === controller) {
        connAbortRef.current = null;
      }
      if (!controller.signal.aborted) {
        setConnLoading(false);
      }
    }
  };

  const handleRotateToken = async () => {
    if (!connData || rotatingToken) return;
    const targetDeviceId = connData.device_id;
    connAbortRef.current?.abort();
    const controller = new AbortController();
    connAbortRef.current = controller;

    setRotatingToken(true);
    try {
      await apiClient.rotateDeviceToken(targetDeviceId, {
        signal: controller.signal,
      });
      if (controller.signal.aborted) return;
      const fresh = await apiClient.getDeviceConnection(targetDeviceId, {
        signal: controller.signal,
      });
      if (controller.signal.aborted) return;

      setJustCreatedConn((prev) =>
        prev && prev.device.device_id === fresh.device_id
          ? { ...prev, connection: fresh }
          : prev,
      );

      if (connActiveDeviceIdRef.current !== targetDeviceId) return;
      setConnData(fresh);
      setShowToken(true);
      toast.success(`已轮换 ${targetDeviceId} 的设备接入 Token`, {
        description: "旧 Token 已立即失效，代码示例已同步刷新。",
      });
    } catch (err) {
      if (controller.signal.aborted || isAbortError(err)) return;
      if (err instanceof ApiClientError) {
        toast.error(`[${err.errorCode}] ${err.message}`);
      } else {
        toast.error("轮换 Token 失败");
      }
    } finally {
      if (connAbortRef.current === controller) {
        connAbortRef.current = null;
      }
      setRotatingToken(false);
    }
  };

  const handleAddExtraField = (presetKey = "", presetVal = "") => {
    const nextId = extraRowSeqRef.current;
    extraRowSeqRef.current += 1;
    setTestExtraFields((prev) => [...prev, { id: nextId, key: presetKey, value: presetVal }]);
  };

  const handleUpdateExtraField = (id: number, field: "key" | "value", nextVal: string) => {
    setTestExtraFields((prev) =>
      prev.map((row) => (row.id === id ? { ...row, [field]: nextVal } : row)),
    );
  };

  const handleRemoveExtraField = (id: number) => {
    setTestExtraFields((prev) => prev.filter((row) => row.id !== id));
  };

  const handleFillOilPressurePreset = () => {
    setTestExtraFields((prev) => {
      const existingIdx = prev.findIndex((r) => r.key.trim().toLowerCase() === "oil_pressure");
      if (existingIdx >= 0) {
        return prev.map((r, idx) => (idx === existingIdx ? { ...r, value: "4.8" } : r));
      }
      const nextId = extraRowSeqRef.current;
      extraRowSeqRef.current += 1;
      return [...prev, { id: nextId, key: "oil_pressure", value: "4.8" }];
    });
  };

  const handleSendTestHttpFrame = async () => {
    if (!connData || sendingTest) return;
    const temperature = Number(testTemp);
    const vibration = Number(testVib);
    const current = Number(testCurr);
    const rpm = Number(testRpm);
    if (
      !Number.isFinite(temperature) ||
      !Number.isFinite(vibration) ||
      !Number.isFinite(current) ||
      !Number.isFinite(rpm)
    ) {
      setTestError("请输入有效的温度、振动、电流与转速数值。");
      return;
    }

    const extraPayload: Record<string, number> = Object.create(null);
    let extraCount = 0;
    for (const row of testExtraFields) {
      const rawKey = row.key.trim();
      const rawVal = row.value.trim();
      if (!rawKey && !rawVal) continue;
      const keyCheck = validateClientMetricKey(rawKey, { allowBuiltin: false });
      if (!keyCheck.ok) {
        setTestError(`扩展字段「${rawKey || "未命名"}」：${keyCheck.error}`);
        return;
      }
      const numVal = Number(rawVal);
      if (!rawVal || !Number.isFinite(numVal)) {
        setTestError(`扩展字段「${keyCheck.key}」的数值必须为合法有限数字。`);
        return;
      }
      if (!Object.prototype.hasOwnProperty.call(extraPayload, keyCheck.key)) {
        extraCount += 1;
      }
      extraPayload[keyCheck.key] = numVal;
    }

    setSendingTest(true);
    setTestError(null);
    try {
      const receipt = await apiClient.ingestHttpTelemetry(
        connData.device_id,
        connData.ingest_token,
        {
          temperature,
          vibration,
          current,
          rpm,
          ...(extraCount > 0 ? { extra: extraPayload } : {}),
        },
      );
      setLastSentExtraCount(extraCount);
      setTestReceipt(receipt);
      toast.success(
        extraCount > 0
          ? `HTTP 遥测帧入库成功（含 ${extraCount} 项扩展指标 · 健康分 ${receipt.health_score.toFixed(1)}）`
          : `HTTP 遥测帧入库成功（#${receipt.telemetry_record_id} · 健康分 ${receipt.health_score.toFixed(1)}）`,
      );
      void loadAll(false);
    } catch (err) {
      const msg =
        err instanceof ApiClientError
          ? `[${err.errorCode}] ${err.message}`
          : err instanceof Error
            ? err.message
            : "HTTP 遥测测试推送失败";
      setTestError(msg);
      toast.error(msg);
    } finally {
      setSendingTest(false);
    }
  };

  const brokerLabel = !ingestStatus
    ? "正在检测协议接入面…"
    : ingestStatus.broker_mode === "embedded"
      ? `内嵌 Broker · ${ingestStatus.mqtt_host}:${ingestStatus.mqtt_port}`
      : ingestStatus.broker_mode === "external"
        ? `外部 Broker · ${ingestStatus.mqtt_host}:${ingestStatus.mqtt_port}`
        : "MQTT Broker 未启用";

  const activeSnippet = connData
    ? snippetTab === "curl"
      ? connData.curl_example
      : snippetTab === "python"
        ? connData.python_http_example
        : connData.mqtt_example
    : "";

  const snippetHasToken = Boolean(
    connData?.ingest_token && activeSnippet.includes(connData.ingest_token),
  );

  const displayedSnippet =
    !showToken && connData?.ingest_token && snippetHasToken
      ? activeSnippet.split(connData.ingest_token).join("••••••••••••••••")
      : activeSnippet;

  return (
    <div data-assets-ingest-view="true" className="w-full space-y-4">
      {/* Compact Editorial Header */}
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div className="min-w-0">
          <div className="text-[10.5px] font-medium uppercase tracking-[0.2em] text-[var(--text-muted)]">
            UNIFIED PROTOCOL INGESTION &amp; ASSETS
          </div>
          <h2 className="mt-0.5 text-xl sm:text-2xl font-semibold tracking-tight text-[var(--text-primary)]">
            设备接入与产线管理
          </h2>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {canWrite && (
            <>
              <RippleButton
                variant="glass"
                size="sm"
                data-create-line-btn="true"
                onClick={openCreateLineModal}
              >
                <Plus className="h-3.5 w-3.5" />
                <span>新建产线</span>
              </RippleButton>
              <RippleButton
                variant="apple"
                size="sm"
                data-create-device-btn="true"
                onClick={() => openCreateDeviceModal()}
              >
                <Plus className="h-3.5 w-3.5" />
                <span>添加设备</span>
              </RippleButton>
            </>
          )}
          <button
            type="button"
            aria-label="刷新设备接入状态"
            onClick={() => void loadAll(true)}
            disabled={refreshing}
            className="flex h-8 w-8 items-center justify-center rounded-full text-[var(--text-muted)] transition-colors hover:bg-[var(--glass-pill-bg)] hover:text-[var(--text-primary)] cursor-pointer disabled:opacity-40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400"
          >
            <RefreshCw className={cn("h-3.5 w-3.5", refreshing && "animate-spin")} />
          </button>
        </div>
      </div>

      {/* Section 1: Streamlined Unified Protocol Data-Plane Live Status Bar */}
      <AppleSurface
        as="section"
        data-ingest-status-bar="true"
        className="liquid-glass-elevated rounded-2xl px-4 py-3.5 space-y-3"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <span className="relative flex h-2 w-2">
              {ingestStatus?.mqtt_connected && (
                <span className="animate-pulse-ring absolute inline-flex h-full w-full rounded-full bg-emerald-400" />
              )}
              <span
                className={cn(
                  "relative inline-flex h-2 w-2 rounded-full",
                  ingestStatus?.mqtt_connected
                    ? "bg-emerald-500"
                    : ingestStatus?.broker_mode === "disabled"
                      ? "bg-zinc-400"
                      : "bg-amber-400",
                )}
              />
            </span>
            <span className="font-mono text-xs font-medium text-[var(--text-primary)]">
              {brokerLabel}
            </span>
            <Badge variant={ingestStatus?.mqtt_subscriber_active ? "ok" : "neutral"}>
              {ingestStatus?.mqtt_subscriber_active ? "MQTT 订阅就绪" : "MQTT 待命"}
            </Badge>
            <Badge variant={ingestStatus?.live_stream_running ? "info" : "neutral"}>
              {ingestStatus?.live_stream_running ? "实时协议流运行中" : "实时流待命"}
            </Badge>
          </div>
          <span className="hidden md:inline text-[11px] text-[var(--text-muted)]">
            内置协议模拟与外部真实硬件共享同一 MQTT / HTTP 入库管道
          </span>
        </div>

        {loading && !ingestStatus ? (
          <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
            {[0, 1, 2, 3].map((i) => (
              <Skeleton key={i} className="h-12 rounded-xl" />
            ))}
          </div>
        ) : (
          <div className="grid grid-cols-2 gap-y-3 sm:grid-cols-4 border-t border-[var(--glass-hairline)] pt-2.5 sm:divide-x sm:divide-[var(--glass-hairline)]">
            <div className="pr-3 sm:pr-4">
              <div className="flex items-center gap-1.5 text-[10.5px] text-[var(--text-muted)]">
                <Radio className="h-3 w-3 text-sky-500" />
                <span>MQTT 累计入库帧</span>
              </div>
              <div className="mt-0.5 flex items-baseline gap-2">
                <span
                  data-ingest-mqtt-count="true"
                  className="font-mono text-lg font-medium tabular-nums text-[var(--text-primary)]"
                >
                  <NumberTicker value={ingestStatus?.mqtt_messages_ingested ?? 0} />
                </span>
                <span className="font-mono text-[10.5px] tabular-nums text-[var(--text-muted)]">
                  {ingestStatus?.mqtt_devices ?? 0} 台设备
                </span>
              </div>
            </div>

            <div className="pl-3 sm:px-4">
              <div className="flex items-center gap-1.5 text-[10.5px] text-[var(--text-muted)]">
                <Wifi className="h-3 w-3 text-violet-500" />
                <span>HTTP 累计入库帧</span>
              </div>
              <div className="mt-0.5 flex items-baseline gap-2">
                <span
                  data-ingest-http-count="true"
                  className="font-mono text-lg font-medium tabular-nums text-[var(--text-primary)]"
                >
                  <NumberTicker value={ingestStatus?.http_messages_ingested ?? 0} />
                </span>
                <span className="font-mono text-[10.5px] tabular-nums text-[var(--text-muted)]">
                  {ingestStatus?.http_devices ?? 0} 台设备
                </span>
              </div>
            </div>

            <div className="pr-3 sm:px-4">
              <div className="flex items-center gap-1.5 text-[10.5px] text-[var(--text-muted)]">
                <Cpu className="h-3 w-3 text-emerald-500" />
                <span>内置协议模拟</span>
              </div>
              <div className="mt-0.5 flex items-baseline gap-2">
                <span className="font-mono text-lg font-medium tabular-nums text-[var(--text-primary)]">
                  <NumberTicker value={ingestStatus?.active_simulated_devices ?? 0} />
                </span>
                <span className="text-[10.5px] text-[var(--text-muted)]">
                  / {devices.length} 台总设备
                </span>
              </div>
            </div>

            <div className="pl-3 sm:pl-4">
              <div className="flex items-center gap-1.5 text-[10.5px] text-[var(--text-muted)]">
                <Activity className="h-3 w-3 text-[var(--text-secondary)]" />
                <span>最近协议入库</span>
              </div>
              <div className="mt-1 space-y-0.5 font-mono text-[10.5px] tabular-nums text-[var(--text-secondary)]">
                <div>
                  MQTT{" "}
                  {ingestStatus?.last_mqtt_ingest_at
                    ? formatShortTime(ingestStatus.last_mqtt_ingest_at)
                    : "—"}
                </div>
                <div>
                  HTTP{" "}
                  {ingestStatus?.last_http_ingest_at
                    ? formatShortTime(ingestStatus.last_http_ingest_at)
                    : "—"}
                </div>
              </div>
            </div>
          </div>
        )}
      </AppleSurface>

      {errorMsg && (
        <div className="flex items-center justify-between gap-3 rounded-2xl border border-[var(--semantic-danger-border)] bg-[var(--semantic-danger-soft)] px-4 py-3 text-xs text-rose-700 dark:text-rose-200">
          <div className="flex items-center gap-2">
            <AlertTriangle className="h-4 w-4 shrink-0" />
            <span>{errorMsg}</span>
          </div>
          <RippleButton variant="glass" size="xs" onClick={() => void loadAll(true)}>
            重试
          </RippleButton>
        </div>
      )}

      {canWrite && justCreatedConn && (
        <div
          data-just-created-banner="true"
          className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-[var(--semantic-ok-border)] bg-[var(--semantic-ok-soft)] px-4 py-3 text-xs"
        >
          <div className="min-w-0">
            <span className="font-medium text-emerald-800 dark:text-emerald-200">
              设备 <code className="font-mono">{justCreatedConn.device.device_id}</code>（
              {justCreatedConn.device.name}）已创建就绪
            </span>
            <span className="ml-2 text-emerald-700/85 dark:text-emerald-300/85">
              可立即查看 X-Device-Token 与推送命令，或发送首帧 HTTP 测试遥测。
            </span>
          </div>
          <div className="flex items-center gap-2">
            <RippleButton
              variant="apple"
              size="xs"
              data-open-created-conn="true"
              onClick={() =>
                void openConnectionModal(
                  justCreatedConn.device,
                  justCreatedConn.connection,
                )
              }
            >
              <KeyRound className="h-3 w-3" />
              <span>打开接入凭证与测试</span>
            </RippleButton>
            <button
              type="button"
              onClick={() => setJustCreatedConn(null)}
              className="px-2 py-1 text-[11px] text-[var(--text-muted)] hover:text-[var(--text-primary)] cursor-pointer"
            >
              忽略
            </button>
          </div>
        </div>
      )}

      {/* Section 2: Master-Detail Workspace (Desktop: 300px Left Line Sidebar + Right Device Ledger | <lg: Top Searchable Line Bar + Device Ledger) */}
      <div
        data-assets-master-detail="true"
        className="grid grid-cols-1 gap-4 lg:grid-cols-[300px_minmax(0,1fr)] items-start"
      >
        {/* Narrow / Mobile (< lg) Searchable Production Line Bar */}
        <div
          data-assets-mobile-line-selector="true"
          className="lg:hidden space-y-2"
        >
          <div className="flex items-center justify-between px-1 text-xs">
            <span className="inline-flex items-center gap-1.5 font-semibold text-[var(--text-primary)]">
              <Factory className="h-3.5 w-3.5 text-[var(--text-muted)]" />
              <span>产线筛选</span>
              <span className="font-mono text-[11px] font-normal tabular-nums text-[var(--text-muted)]">
                {lines.length}
              </span>
            </span>
            {canDelete && selectedLineSummary && (
              <button
                type="button"
                aria-label={`删除当前产线 ${selectedLineSummary.line_id}`}
                data-mobile-delete-selected-line="true"
                onClick={() => requestDeleteLineFromSummary(selectedLineSummary)}
                className="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] text-[var(--text-muted)] transition-colors hover:bg-rose-500/10 hover:text-rose-500 cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400"
              >
                <Trash2 className="h-3 w-3" />
                <span>删除产线</span>
              </button>
            )}
          </div>
          <SmartLineSelector
            lines={lineSummaries}
            value={selectedLineFilter}
            onChange={(nextLine) => {
              setSelectedLineFilter(nextLine);
              setCurrentPage(1);
            }}
            totalDevices={lineTotals.deviceCount}
            totalOnline={lineTotals.onlineCount}
            totalAlerts={lineTotals.alertCount}
            mode="combobox"
            canDelete={canDelete}
            onRequestDeleteLine={requestDeleteLineFromSummary}
            testScope="assets-mobile"
          />
        </div>

        {/* Desktop (>= lg) Master Left Sidebar: Production Lines Navigation */}
        <aside
          aria-label="产线导航"
          data-assets-line-sidebar="true"
          className="hidden lg:block"
        >
        <AppleSurface
          className="liquid-glass-elevated flex flex-col overflow-hidden rounded-2xl"
        >
          <div className="space-y-2.5 border-b border-[var(--glass-hairline)] p-3.5">
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Factory className="h-3.5 w-3.5 text-[var(--text-muted)]" />
                <h3 className="m-0 text-xs font-semibold text-[var(--text-primary)]">
                  产线导航
                </h3>
                <span
                  data-assets-line-count="true"
                  className="rounded-full bg-[var(--glass-pill-bg)] px-1.5 py-0.5 font-mono text-[10.5px] tabular-nums text-[var(--text-muted)]"
                >
                  {lines.length}
                </span>
              </div>
              {canWrite && (
                <button
                  type="button"
                  aria-label="快速新建产线"
                  title="新建产线"
                  onClick={openCreateLineModal}
                  className="inline-flex h-6 w-6 items-center justify-center rounded-full text-[var(--text-muted)] transition-colors hover:bg-[var(--glass-pill-bg)] hover:text-[var(--text-primary)] cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400"
                >
                  <Plus className="h-3.5 w-3.5" />
                </button>
              )}
            </div>

            {/* Instant Line Search Box */}
            <div className="relative">
              <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-[var(--text-muted)]" />
              <input
                type="text"
                value={lineSearchQuery}
                onChange={(e) => setLineSearchQuery(e.target.value)}
                placeholder="搜索产线名称或 ID…"
                aria-label="搜索产线"
                data-assets-line-search="true"
                className="h-8 w-full rounded-xl border border-[var(--glass-border)] bg-[var(--glass-input-bg)] pl-8 pr-7 text-xs text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:border-[var(--glass-border-strong)] focus:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400"
              />
              {lineSearchQuery && (
                <button
                  type="button"
                  aria-label="清空产线搜索"
                  data-assets-line-search-clear="true"
                  onClick={() => setLineSearchQuery("")}
                  className="absolute right-2 top-2 flex h-4 w-4 items-center justify-center rounded-full text-[var(--text-muted)] hover:text-[var(--text-primary)] cursor-pointer"
                >
                  <X className="h-3 w-3" />
                </button>
              )}
            </div>
          </div>

          {/* Pinned First Item: All Production Lines */}
          <div className="border-b border-[var(--glass-hairline)] p-2">
            <button
              type="button"
              data-line-nav-item="all"
              data-selected={selectedLineFilter === "all" ? "true" : undefined}
              onClick={() => {
                setSelectedLineFilter("all");
                setCurrentPage(1);
              }}
              className={cn(
                "flex w-full items-center justify-between gap-2 rounded-xl px-2.5 py-2 text-left transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400",
                selectedLineFilter === "all"
                  ? "bg-black/[0.06] dark:bg-white/[0.09] ring-1 ring-inset ring-black/[0.06] dark:ring-white/[0.1]"
                  : "hover:bg-[var(--surface-subtle)]",
              )}
            >
              <div className="min-w-0">
                <div className="flex items-center gap-1.5 text-xs font-semibold text-[var(--text-primary)]">
                  <span>全部产线</span>
                  <span className="font-mono text-[10.5px] font-normal tabular-nums text-[var(--text-muted)]">
                    {lines.length} 条
                  </span>
                </div>
                <div className="mt-1 flex items-center gap-2 font-mono text-[10.5px] tabular-nums text-[var(--text-muted)]">
                  <span>设备 {lineTotals.deviceCount}</span>
                  <span className="text-emerald-600 dark:text-emerald-400">
                    在线 {lineTotals.onlineCount}
                  </span>
                  <span
                    className={cn(
                      lineTotals.alertCount > 0
                        ? "text-amber-600 dark:text-amber-400"
                        : "text-[var(--text-muted)]",
                    )}
                  >
                    告警 {lineTotals.alertCount}
                  </span>
                </div>
              </div>
              {selectedLineFilter === "all" && (
                <Check className="h-3.5 w-3.5 shrink-0 text-[var(--text-primary)]" />
              )}
            </button>
          </div>

          {/* Independently Scrollable Compact Line List */}
          <div
            data-assets-line-list="true"
            className="max-h-[480px] overflow-y-auto p-2 space-y-1"
          >
            {loading && lines.length === 0 ? (
              <div className="space-y-1.5 p-1">
                {[0, 1, 2, 3].map((i) => (
                  <Skeleton key={i} className="h-14 rounded-xl" />
                ))}
              </div>
            ) : filteredSidebarLines.length === 0 ? (
              <div className="space-y-2 py-8 text-center text-xs text-[var(--text-muted)]">
                <div>未找到匹配的产线</div>
                {lineSearchQuery && (
                  <button
                    type="button"
                    onClick={() => setLineSearchQuery("")}
                    className="text-[11px] font-medium text-[var(--text-primary)] hover:underline cursor-pointer"
                  >
                    清空搜索词
                  </button>
                )}
              </div>
            ) : (
              filteredSidebarLines.map((line) => {
                const isSelected = selectedLineFilter === line.line_id;
                const hasAlert = line.alert_count > 0 || line.fault_count > 0;
                return (
                  <div
                    key={line.line_id}
                    data-line-card={line.line_id}
                    data-selected={isSelected ? "true" : undefined}
                    className={cn(
                      "group relative flex items-start gap-1 rounded-xl p-1 transition-colors",
                      isSelected
                        ? "bg-black/[0.06] dark:bg-white/[0.09] ring-1 ring-inset ring-black/[0.06] dark:ring-white/[0.1]"
                        : "hover:bg-[var(--surface-subtle)]",
                    )}
                  >
                    <button
                      type="button"
                      aria-pressed={isSelected}
                      data-line-nav-item={line.line_id}
                      data-selected={isSelected ? "true" : undefined}
                      onClick={() => {
                        setSelectedLineFilter(line.line_id);
                        setCurrentPage(1);
                      }}
                      className="min-w-0 flex-1 rounded-lg px-1.5 py-1 text-left cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400"
                    >
                      <div className="flex items-center gap-1.5">
                        {hasAlert && (
                          <span
                            aria-hidden="true"
                            className="h-1.5 w-1.5 shrink-0 rounded-full bg-amber-500 dark:bg-amber-400"
                          />
                        )}
                        <span className="truncate text-xs font-medium text-[var(--text-primary)]">
                          {line.name}
                        </span>
                      </div>
                      <div className="mt-0.5 flex items-center gap-1.5 font-mono text-[10.5px] text-[var(--text-muted)]">
                        <span className="truncate">{line.line_id}</span>
                        {line.location && (
                          <span className="truncate font-sans opacity-80">
                            · {line.location}
                          </span>
                        )}
                      </div>
                      <div className="mt-1 flex items-center gap-2 font-mono text-[10.5px] tabular-nums text-[var(--text-muted)]">
                        <span>设备 {line.device_count}</span>
                        <span className="text-emerald-600 dark:text-emerald-400">
                          在线 {line.online_count}
                        </span>
                        <span
                          className={cn(
                            hasAlert
                              ? "font-medium text-amber-600 dark:text-amber-400"
                              : "text-[var(--text-muted)]",
                          )}
                        >
                          告警 {line.alert_count}
                        </span>
                      </div>
                    </button>

                    {canDelete && (
                      <button
                        type="button"
                        aria-label={`删除产线 ${line.line_id}`}
                        data-line-delete-btn={line.line_id}
                        onClick={() => requestDeleteLineFromSummary(line)}
                        className="mt-1 mr-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-full text-[var(--text-muted)] opacity-60 transition-colors hover:bg-rose-500/10 hover:text-rose-500 hover:opacity-100 focus-visible:opacity-100 cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400"
                      >
                        <Trash2 className="h-3 w-3" />
                      </button>
                    )}
                  </div>
                );
              })
            )}
          </div>
        </AppleSurface>
        </aside>

        {/* Right Detail Panel: Device Ingestion Ledger */}
        <section
          data-assets-device-panel="true"
          className="min-w-0 space-y-3"
        >
          {/* Context Header */}
          <div
            data-assets-ledger-context="true"
            className="flex flex-wrap items-center justify-between gap-2 px-0.5"
          >
            <div className="flex min-w-0 flex-wrap items-center gap-2">
              <h3 className="m-0 truncate text-sm font-semibold text-[var(--text-primary)]">
                {selectedLineSummary ? selectedLineSummary.name : "全部产线 · 设备台账"}
              </h3>
              {selectedLineSummary && (
                <Badge variant="mono">{selectedLineSummary.line_id}</Badge>
              )}
              <span
                data-assets-device-count="true"
                className="font-mono text-xs tabular-nums text-[var(--text-muted)]"
              >
                {filteredDevices.length === devices.length
                  ? `${devices.length} 台`
                  : `${filteredDevices.length} / ${devices.length} 台`}
              </span>
              {selectedLineSummary && (
                <button
                  type="button"
                  data-assets-reset-line-btn="true"
                  onClick={() => {
                    setSelectedLineFilter("all");
                    setCurrentPage(1);
                  }}
                  className="text-[11px] text-[var(--text-muted)] transition-colors hover:text-[var(--text-primary)] cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400 rounded-md px-1"
                >
                  查看全部产线
                </button>
              )}
            </div>

            {canWrite && selectedLineSummary && (
              <RippleButton
                variant="glass"
                size="xs"
                data-add-device-in-line-btn="true"
                onClick={() => openCreateDeviceModal(selectedLineSummary.line_id)}
              >
                <Plus className="h-3 w-3" />
                <span>向 {selectedLineSummary.line_id} 添加设备</span>
              </RippleButton>
            )}
          </div>

          {/* Device Search + Protocol & Status Filters */}
          <div
            data-assets-filter-toolbar="true"
            className="flex flex-col gap-2 sm:flex-row sm:flex-wrap sm:items-center sm:justify-between"
          >
            <div className="relative min-w-0 flex-1 sm:min-w-[200px] sm:max-w-[300px]">
              <Search className="pointer-events-none absolute left-2.5 top-2.5 h-3.5 w-3.5 text-[var(--text-muted)]" />
              <input
                type="text"
                value={deviceSearchQuery}
                onChange={(e) => {
                  setDeviceSearchQuery(e.target.value);
                  setCurrentPage(1);
                }}
                placeholder="搜索设备名 / device_id / 类型…"
                aria-label="搜索台账设备"
                data-assets-device-search="true"
                className="h-8 w-full rounded-xl border border-[var(--glass-border)] bg-[var(--glass-input-bg)] pl-8 pr-7 text-xs text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:border-[var(--glass-border-strong)] focus:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400"
              />
              {deviceSearchQuery && (
                <button
                  type="button"
                  aria-label="清空设备搜索"
                  data-assets-device-search-clear="true"
                  onClick={() => {
                    setDeviceSearchQuery("");
                    setCurrentPage(1);
                  }}
                  className="absolute right-2 top-2 flex h-4 w-4 items-center justify-center rounded-full text-[var(--text-muted)] hover:text-[var(--text-primary)] cursor-pointer"
                >
                  <X className="h-3 w-3" />
                </button>
              )}
            </div>

            <div className="flex flex-wrap items-center gap-2">
              {/* Protocol Filter */}
              <div
                role="tablist"
                aria-label="协议筛选"
                data-assets-protocol-filter="true"
                className="inline-flex items-center gap-0.5 rounded-full bg-[var(--glass-pill-bg)] p-0.5"
              >
                {(
                  [
                    { id: "all", label: "全部协议" },
                    { id: "mqtt", label: "MQTT" },
                    { id: "http", label: "HTTP" },
                  ] as const
                ).map((opt) => {
                  const active = protocolFilter === opt.id;
                  return (
                    <button
                      key={opt.id}
                      type="button"
                      role="tab"
                      aria-selected={active}
                      data-assets-protocol-tab={opt.id}
                      onClick={() => {
                        setProtocolFilter(opt.id);
                        setCurrentPage(1);
                      }}
                      className={cn(
                        "relative whitespace-nowrap rounded-full px-2.5 py-1 text-[11px] font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400",
                        opt.id !== "all" && "font-mono",
                        active
                          ? "text-[var(--text-primary)]"
                          : "text-[var(--text-muted)] hover:text-[var(--text-primary)]",
                      )}
                    >
                      {active && (
                        <motion.span
                          layoutId="assets-protocol-pill"
                          transition={APPLE_SPRING}
                          aria-hidden="true"
                          className="liquid-pill-active pointer-events-none absolute inset-0 rounded-full"
                        />
                      )}
                      <span className="relative z-10">{opt.label}</span>
                    </button>
                  );
                })}
              </div>

              {/* Status Filter */}
              <div
                role="tablist"
                aria-label="设备状态筛选"
                data-assets-status-filter="true"
                className="inline-flex items-center gap-0.5 rounded-full bg-[var(--glass-pill-bg)] p-0.5"
              >
                {(
                  [
                    { id: "all", label: "全部" },
                    { id: "alert", label: "告警" },
                    { id: "online", label: "在线" },
                    { id: "offline", label: "离线" },
                  ] as const
                ).map((opt) => {
                  const active = statusFilter === opt.id;
                  return (
                    <button
                      key={opt.id}
                      type="button"
                      role="tab"
                      aria-selected={active}
                      data-assets-status-tab={opt.id}
                      onClick={() => {
                        setStatusFilter(opt.id);
                        setCurrentPage(1);
                      }}
                      className={cn(
                        "relative whitespace-nowrap rounded-full px-2.5 py-1 text-[11px] font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400",
                        active
                          ? "text-[var(--text-primary)]"
                          : "text-[var(--text-muted)] hover:text-[var(--text-primary)]",
                      )}
                    >
                      {active && (
                        <motion.span
                          layoutId="assets-status-pill"
                          transition={APPLE_SPRING}
                          aria-hidden="true"
                          className="liquid-pill-active pointer-events-none absolute inset-0 rounded-full"
                        />
                      )}
                      <span className="relative z-10">{opt.label}</span>
                    </button>
                  );
                })}
              </div>
            </div>
          </div>

          {/* Device List Container */}
          <AppleSurface className="liquid-glass-elevated overflow-hidden rounded-2xl">
            {loading && devices.length === 0 ? (
              <div className="space-y-2 p-4">
                {[0, 1, 2, 3].map((i) => (
                  <Skeleton key={i} className="h-14 rounded-xl" />
                ))}
              </div>
            ) : filteredDevices.length === 0 ? (
              <div
                data-assets-empty-devices="true"
                className="py-12 text-center text-xs text-[var(--text-muted)]"
              >
                <div>
                  {hasDeviceFilters
                    ? "当前筛选条件下暂无匹配设备。"
                    : selectedLineFilter !== "all"
                      ? "当前产线下暂未接入设备。"
                      : "当前暂无已接入设备。"}
                </div>
                <div className="mt-3 flex flex-wrap items-center justify-center gap-2">
                  {hasDeviceFilters && (
                    <RippleButton
                      variant="glass"
                      size="xs"
                      data-assets-clear-filters-btn="true"
                      onClick={() => {
                        setDeviceSearchQuery("");
                        setProtocolFilter("all");
                        setStatusFilter("all");
                        setCurrentPage(1);
                      }}
                    >
                      <X className="h-3 w-3" />
                      <span>清空设备筛选</span>
                    </RippleButton>
                  )}
                  {selectedLineFilter !== "all" && (
                    <RippleButton
                      variant="glass"
                      size="xs"
                      data-assets-empty-reset-line-btn="true"
                      onClick={() => {
                        setSelectedLineFilter("all");
                        setCurrentPage(1);
                      }}
                    >
                      <Factory className="h-3 w-3" />
                      <span>查看全部产线</span>
                    </RippleButton>
                  )}
                  {canWrite && (
                    <RippleButton
                      variant="apple"
                      size="xs"
                      onClick={() => openCreateDeviceModal()}
                    >
                      <Plus className="h-3 w-3" />
                      <span>立即添加设备</span>
                    </RippleButton>
                  )}
                </div>
              </div>
            ) : (
              <div
                data-assets-device-list="true"
                className="divide-y divide-[var(--glass-hairline)]"
              >
                {paginatedDevices.items.map((dev, idx) => {
                  const st = getOwn(STATUS_DOT, dev.status) ?? STATUS_DOT.running;
                  const isHttp = dev.protocol === "http";
                  return (
                    <motion.div
                      key={dev.device_id}
                      initial={prefersReduced ? false : { opacity: 0, y: 6 }}
                      animate={{ opacity: 1, y: 0 }}
                      transition={{
                        duration: 0.2,
                        delay: appleStaggerDelay(idx, 0.022),
                        ease: APPLE_EASE,
                      }}
                      data-asset-device-row={dev.device_id}
                      className="flex flex-col gap-3 px-4 py-3 sm:flex-row sm:items-center sm:justify-between sm:px-5 transition-colors hover:bg-[var(--surface-subtle)]"
                    >
                      <div className="flex min-w-0 flex-1 items-start gap-3 sm:items-center">
                        <span
                          title={st.label}
                          className={cn(
                            "mt-1.5 sm:mt-0 h-2 w-2 shrink-0 rounded-full",
                            st.dot,
                          )}
                        />
                        <div className="min-w-0 flex-1">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className="truncate text-[13.5px] font-medium text-[var(--text-primary)]">
                              {dev.name}
                            </span>
                            <span
                              className={cn(
                                "inline-flex items-center rounded-full border px-2 py-0.5 font-mono text-[10px] font-medium uppercase leading-none",
                                isHttp
                                  ? "border-violet-500/25 bg-violet-500/10 text-violet-700 dark:text-violet-300"
                                  : "border-sky-500/25 bg-sky-500/10 text-sky-700 dark:text-sky-300",
                              )}
                            >
                              {dev.protocol}
                            </span>
                            <span
                              className={cn(
                                "inline-flex items-center rounded-full border px-2 py-0.5 text-[10px] font-medium leading-none",
                                dev.simulator_enabled
                                  ? "border-[var(--glass-border)] bg-[var(--glass-pill-bg)] text-[var(--text-secondary)]"
                                  : "border-emerald-500/25 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300",
                              )}
                            >
                              {dev.simulator_enabled ? "内置协议模拟" : "外部接入"}
                            </span>
                          </div>
                          <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 font-mono text-[11px] text-[var(--text-muted)]">
                            <span>{dev.device_id}</span>
                            <span>·</span>
                            <span>{dev.line_id}</span>
                            <span>·</span>
                            <span>{dev.device_type}</span>
                            {dev.mqtt_topic && dev.protocol === "mqtt" && (
                              <>
                                <span className="hidden xl:inline">·</span>
                                <span className="hidden xl:inline truncate max-w-[220px]">
                                  {dev.mqtt_topic}
                                </span>
                              </>
                            )}
                          </div>
                        </div>
                      </div>

                      <div className="flex flex-wrap items-center justify-between gap-2.5 sm:justify-end">
                        <div className="text-right font-mono text-xs tabular-nums">
                          <div className="text-[var(--text-primary)]">
                            {dev.latest_health_score !== null &&
                            Number.isFinite(dev.latest_health_score)
                              ? `${dev.latest_health_score.toFixed(1)} 分`
                              : "待首帧"}
                          </div>
                          <div className="text-[10.5px] text-[var(--text-muted)]">
                            {st.label}
                          </div>
                        </div>

                        <div className="flex flex-wrap items-center gap-1.5">
                          <RippleButton
                            variant="glass"
                            size="xs"
                            data-device-metrics-btn={dev.device_id}
                            title={`查看或配置 ${dev.device_id} 物模型指标`}
                            onClick={() =>
                              setMetricsModalDevice({
                                device_id: dev.device_id,
                                name: dev.name,
                                line_id: dev.line_id,
                              })
                            }
                          >
                            <SlidersHorizontal className="h-3 w-3" />
                            <span>物模型指标</span>
                          </RippleButton>
                          {onJumpToKnowledge && (
                            <RippleButton
                              variant="glass"
                              size="xs"
                              data-device-kb-btn={dev.device_id}
                              title={`查看或管理 ${dev.device_id} 专属维修手册`}
                              onClick={() => onJumpToKnowledge(dev.device_id)}
                            >
                              <BookOpen className="h-3 w-3" />
                              <span>手册</span>
                            </RippleButton>
                          )}
                          {canWrite && (
                            <>
                              <RippleButton
                                variant="glass"
                                size="xs"
                                data-device-conn-btn={dev.device_id}
                                onClick={() => void openConnectionModal(dev)}
                              >
                                <KeyRound className="h-3 w-3" />
                                <span>接入凭证</span>
                              </RippleButton>
                              <button
                                type="button"
                                aria-label={`编辑设备 ${dev.device_id}`}
                                onClick={() => openEditDeviceModal(dev)}
                                className="flex h-7 w-7 items-center justify-center rounded-full border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] text-[var(--text-secondary)] transition-colors hover:border-[var(--glass-border-strong)] hover:text-[var(--text-primary)] cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400"
                              >
                                <Pencil className="h-3 w-3" />
                              </button>
                            </>
                          )}
                          {canDelete && (
                            <button
                              type="button"
                              aria-label={`删除设备 ${dev.device_id}`}
                              onClick={() => setDeleteDeviceTarget(dev)}
                              className="flex h-7 w-7 items-center justify-center rounded-full border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] text-[var(--text-muted)] transition-colors hover:border-[var(--semantic-danger-border)] hover:text-rose-500 cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400"
                            >
                              <Trash2 className="h-3 w-3" />
                            </button>
                          )}
                        </div>
                      </div>
                    </motion.div>
                  );
                })}
              </div>
            )}

            {/* Pagination Footer */}
            {paginatedDevices.hasPagination && (
              <div
                data-assets-pagination="true"
                className="flex flex-wrap items-center justify-between gap-2 border-t border-[var(--glass-hairline)] bg-[var(--glass-subtle-bg)] px-4 py-2.5 text-xs text-[var(--text-muted)]"
              >
                <span className="font-mono text-[11px] tabular-nums">
                  显示 {paginatedDevices.startIndex + 1}–{paginatedDevices.endIndex} / 共{" "}
                  {paginatedDevices.totalItems} 台 · 第 {paginatedDevices.page}/
                  {paginatedDevices.totalPages} 页
                </span>

                <div className="flex items-center gap-1.5">
                  <button
                    type="button"
                    aria-label="上一页设备"
                    data-assets-page-prev="true"
                    disabled={paginatedDevices.page <= 1}
                    onClick={() => setCurrentPage((p) => Math.max(1, p - 1))}
                    className="inline-flex h-7 items-center gap-1 rounded-full border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] px-2.5 text-[11px] font-medium text-[var(--text-secondary)] transition-colors hover:border-[var(--glass-border-strong)] hover:text-[var(--text-primary)] cursor-pointer disabled:pointer-events-none disabled:opacity-35 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400"
                  >
                    <ChevronLeft className="h-3.5 w-3.5" />
                    <span>上一页</span>
                  </button>
                  <button
                    type="button"
                    aria-label="下一页设备"
                    data-assets-page-next="true"
                    disabled={paginatedDevices.page >= paginatedDevices.totalPages}
                    onClick={() =>
                      setCurrentPage((p) =>
                        Math.min(paginatedDevices.totalPages, p + 1),
                      )
                    }
                    className="inline-flex h-7 items-center gap-1 rounded-full border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] px-2.5 text-[11px] font-medium text-[var(--text-secondary)] transition-colors hover:border-[var(--glass-border-strong)] hover:text-[var(--text-primary)] cursor-pointer disabled:pointer-events-none disabled:opacity-35 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400"
                  >
                    <span>下一页</span>
                    <ChevronRight className="h-3.5 w-3.5" />
                  </button>
                </div>
              </div>
            )}
          </AppleSurface>

          {!canWrite && (
            <p className="px-1 text-xs text-[var(--text-muted)]">
              只读巡检视角：当前账号可查看统一协议数据面与设备台账，新建/编辑设备及查看接入凭证需运维员或管理员权限。
            </p>
          )}
        </section>
      </div>

      {/* Dialog 1: Create Production Line */}
      <Dialog
        open={createLineOpen}
        onOpenChange={(open) => {
          if (!open && !savingLine) setCreateLineOpen(false);
        }}
      >
        <DialogContent className="max-w-[460px]">
          <DialogHeader>
            <DialogTitle>新建产线</DialogTitle>
            <DialogDescription>
              创建后立即同步至「设备监控」筛选条与设备接入下拉列表。
            </DialogDescription>
          </DialogHeader>

          <div className="mt-4 space-y-3.5">
            <label className="block space-y-1.5">
              <span className="text-xs font-medium text-[var(--text-secondary)]">
                产线编号 (line_id) *
              </span>
              <input
                type="text"
                maxLength={32}
                value={newLineId}
                onChange={(e) => setNewLineId(e.target.value)}
                placeholder="例如 line-c"
                data-line-id-input="true"
                className="h-9 w-full rounded-xl border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-3 font-mono text-xs text-[var(--text-primary)] placeholder:font-sans placeholder:text-[var(--text-muted)] focus:border-[var(--glass-border-strong)] focus:outline-none"
              />
              <span className="block text-[10.5px] text-[var(--text-muted)]">
                2-32 位小写字母、数字、连字符或下划线，须以字母或数字开头。
              </span>
            </label>

            <label className="block space-y-1.5">
              <span className="text-xs font-medium text-[var(--text-secondary)]">
                产线名称 *
              </span>
              <input
                type="text"
                maxLength={128}
                value={newLineName}
                onChange={(e) => setNewLineName(e.target.value)}
                placeholder="例如 C 号外部协议接入产线"
                data-line-name-input="true"
                className="h-9 w-full rounded-xl border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-3 text-xs text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:border-[var(--glass-border-strong)] focus:outline-none"
              />
            </label>

            <label className="block space-y-1.5">
              <span className="text-xs font-medium text-[var(--text-secondary)]">
                物理位置（可选）
              </span>
              <input
                type="text"
                maxLength={128}
                value={newLineLocation}
                onChange={(e) => setNewLineLocation(e.target.value)}
                placeholder="例如 三号实验车间"
                data-line-location-input="true"
                className="h-9 w-full rounded-xl border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-3 text-xs text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:border-[var(--glass-border-strong)] focus:outline-none"
              />
            </label>

            <label className="block space-y-1.5">
              <span className="text-xs font-medium text-[var(--text-secondary)]">
                说明描述（可选）
              </span>
              <textarea
                rows={2}
                maxLength={1000}
                value={newLineDesc}
                onChange={(e) => setNewLineDesc(e.target.value)}
                placeholder="产线工艺或外部硬件接入用途…"
                className="w-full resize-none rounded-xl border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-3 py-2 text-xs text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:border-[var(--glass-border-strong)] focus:outline-none"
              />
            </label>
          </div>

          <DialogFooter>
            <RippleButton
              variant="glass"
              size="sm"
              disabled={savingLine}
              onClick={() => setCreateLineOpen(false)}
            >
              取消
            </RippleButton>
            <RippleButton
              variant="apple"
              size="sm"
              disabled={savingLine}
              data-line-submit-btn="true"
              onClick={() => void handleCreateLine()}
            >
              {savingLine ? (
                <>
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  <span>创建中…</span>
                </>
              ) : (
                <span>确认创建</span>
              )}
            </RippleButton>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Dialog 2: Create / Edit Device */}
      <Dialog
        open={deviceModalMode !== null}
        onOpenChange={(open) => {
          if (!open && !savingDevice) setDeviceModalMode(null);
        }}
      >
        <DialogContent className="max-h-[90vh] max-w-[540px] overflow-y-auto p-5 sm:p-6">
          <DialogHeader>
            <DialogTitle>
              {deviceModalMode === "create"
                ? "添加工业设备"
                : `编辑设备 · ${editingDevice?.device_id ?? ""}`}
            </DialogTitle>
            <DialogDescription>
              支持 MQTT 订阅与 HTTP Push 两种标准接入方式；关闭模拟发数后将等待外部真实硬件推送。
            </DialogDescription>
          </DialogHeader>

          <div className="mt-3 space-y-3">
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <label className="block space-y-1.5">
                <span className="text-xs font-medium text-[var(--text-secondary)]">
                  设备编号 (device_id) *
                </span>
                <input
                  type="text"
                  maxLength={64}
                  disabled={deviceModalMode === "edit"}
                  value={devIdInput}
                  onChange={(e) => setDevIdInput(e.target.value)}
                  placeholder="例如 sensor-custom-01"
                  data-dev-id-input="true"
                  className="h-9 w-full rounded-xl border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-3 font-mono text-xs text-[var(--text-primary)] placeholder:font-sans placeholder:text-[var(--text-muted)] focus:border-[var(--glass-border-strong)] focus:outline-none disabled:opacity-60"
                />
              </label>

              <label className="block space-y-1.5">
                <span className="text-xs font-medium text-[var(--text-secondary)]">
                  设备名称 *
                </span>
                <input
                  type="text"
                  maxLength={128}
                  value={devNameInput}
                  onChange={(e) => setDevNameInput(e.target.value)}
                  placeholder="例如 自定义 HTTP 振动传感节点 01"
                  data-dev-name-input="true"
                  className="h-9 w-full rounded-xl border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-3 text-xs text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:border-[var(--glass-border-strong)] focus:outline-none"
                />
              </label>
            </div>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <label className="block space-y-1.5">
                <span className="text-xs font-medium text-[var(--text-secondary)]">
                  所属产线 *
                </span>
                <select
                  value={devLineInput}
                  onChange={(e) => setDevLineInput(e.target.value)}
                  data-dev-line-select="true"
                  className="h-9 w-full rounded-xl border border-[var(--glass-border)] bg-[var(--surface-input)] px-3 font-mono text-xs text-[var(--text-primary)] focus:border-[var(--glass-border-strong)] focus:outline-none"
                >
                  {lines.map((l) => (
                    <option key={l.line_id} value={l.line_id}>
                      {l.line_id} · {l.name}
                    </option>
                  ))}
                </select>
              </label>

              <label className="block space-y-1.5">
                <span className="text-xs font-medium text-[var(--text-secondary)]">
                  设备类型 *
                </span>
                <input
                  type="text"
                  list="device-type-presets"
                  maxLength={64}
                  value={devTypeInput}
                  onChange={(e) => setDevTypeInput(e.target.value)}
                  placeholder="如 vibration_sensor"
                  data-dev-type-input="true"
                  className="h-9 w-full rounded-xl border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-3 font-mono text-xs text-[var(--text-primary)] focus:border-[var(--glass-border-strong)] focus:outline-none"
                />
                <datalist id="device-type-presets">
                  {DEVICE_TYPE_PRESETS.map((p) => (
                    <option key={p.value} value={p.value}>
                      {p.label}
                    </option>
                  ))}
                </datalist>
              </label>
            </div>

            {/* Protocol Segmented Switch */}
            <div className="space-y-1.5">
              <span className="text-xs font-medium text-[var(--text-secondary)]">
                接入协议 *
              </span>
              <div className="grid grid-cols-2 gap-2">
                {(
                  [
                    {
                      id: "mqtt",
                      title: "MQTT",
                      desc: "发布遥测 JSON 至 Broker Topic",
                    },
                    {
                      id: "http",
                      title: "HTTP Push",
                      desc: "携带 X-Device-Token POST 推送",
                    },
                  ] as const
                ).map((p) => {
                  const active = devProtocolInput === p.id;
                  return (
                    <button
                      key={p.id}
                      type="button"
                      data-dev-protocol-opt={p.id}
                      onClick={() => setDevProtocolInput(p.id)}
                      className={cn(
                        "rounded-xl border px-3 py-2.5 text-left transition-colors cursor-pointer",
                        active
                          ? "border-[var(--glass-border-strong)] bg-[var(--surface-hover)]"
                          : "border-[var(--glass-hairline)] bg-[var(--glass-subtle-bg)] hover:border-[var(--glass-border-strong)]",
                      )}
                    >
                      <div className="font-mono text-xs font-semibold text-[var(--text-primary)]">
                        {p.title}
                      </div>
                      <div className="mt-0.5 text-[11px] text-[var(--text-muted)]">
                        {p.desc}
                      </div>
                    </button>
                  );
                })}
              </div>
            </div>

            {/* Simulator Toggle */}
            <div className="flex items-center justify-between gap-4 rounded-xl border border-[var(--glass-hairline)] bg-[var(--glass-subtle-bg)] px-3.5 py-2.5">
              <div className="min-w-0">
                <div className="text-xs font-medium text-[var(--text-primary)]">
                  内置协议模拟器自动发数
                </div>
                <div className="mt-0.5 text-[11px] text-[var(--text-muted)]">
                  对接真实外部传感器或手动 HTTP/MQTT 推送时建议关闭此开关。
                </div>
              </div>
              <Switch
                checked={devSimInput}
                onCheckedChange={setDevSimInput}
                aria-label="是否启用内置协议模拟器自动发数"
                data-dev-sim-switch="true"
              />
            </div>

            {/* Alert Thresholds Section (Admin Editable + Audited / Operator Read-Only Locked) */}
            <div
              data-threshold-section="true"
              data-threshold-locked={canEditThresholds ? "false" : "true"}
              className="border-t border-[var(--glass-hairline)] pt-3.5 space-y-2.5"
            >
              <div className="space-y-1">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="inline-flex items-center gap-1.5 text-xs font-medium text-[var(--text-primary)]">
                    {!canEditThresholds && (
                      <Lock className="h-3.5 w-3.5 shrink-0 text-[var(--text-muted)]" />
                    )}
                    <span>告警阈值配置</span>
                  </span>
                  {!canEditThresholds && (
                    <span
                      data-threshold-lock-badge="true"
                      className="inline-flex items-center gap-1 text-[11px] font-medium text-[var(--text-muted)]"
                    >
                      <Lock className="h-3 w-3 shrink-0" />
                      <span>仅管理员可改</span>
                    </span>
                  )}
                </div>
                <p
                  data-threshold-rbac-note="true"
                  className="m-0 text-[11px] leading-relaxed text-[var(--text-muted)]"
                >
                  {canEditThresholds
                    ? "仅管理员可调整 · 变更前后旧新值自动记入只追加审计日志"
                    : "告警阈值仅限系统管理员修改，可正常调整设备名称/产线/协议"}
                </p>
              </div>

              <div
                className={cn(
                  "space-y-2.5",
                  !canEditThresholds && "opacity-75",
                )}
              >
                <div className="grid grid-cols-3 gap-2">
                  <label className="block space-y-1">
                    <span className="text-[11px] text-[var(--text-muted)]">
                      温度上限 (°C)
                    </span>
                    <input
                      type="number"
                      step="0.5"
                      disabled={!canEditThresholds}
                      readOnly={!canEditThresholds}
                      value={devTempInput}
                      onChange={(e) => {
                        if (canEditThresholds) setDevTempInput(e.target.value);
                      }}
                      placeholder={canEditThresholds ? "默认 75" : "机型默认"}
                      data-threshold-temp-input="true"
                      className={cn(
                        "h-8 w-full rounded-lg border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-2.5 font-mono text-xs text-[var(--text-primary)] focus:border-[var(--glass-border-strong)] focus:outline-none",
                        !canEditThresholds &&
                          "cursor-not-allowed bg-[var(--glass-subtle-bg)] text-[var(--text-secondary)]",
                      )}
                    />
                  </label>
                  <label className="block space-y-1">
                    <span className="text-[11px] text-[var(--text-muted)]">
                      振动上限 (mm/s)
                    </span>
                    <input
                      type="number"
                      step="0.1"
                      disabled={!canEditThresholds}
                      readOnly={!canEditThresholds}
                      value={devVibInput}
                      onChange={(e) => {
                        if (canEditThresholds) setDevVibInput(e.target.value);
                      }}
                      placeholder={canEditThresholds ? "默认 6.0" : "机型默认"}
                      data-threshold-vib-input="true"
                      className={cn(
                        "h-8 w-full rounded-lg border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-2.5 font-mono text-xs text-[var(--text-primary)] focus:border-[var(--glass-border-strong)] focus:outline-none",
                        !canEditThresholds &&
                          "cursor-not-allowed bg-[var(--glass-subtle-bg)] text-[var(--text-secondary)]",
                      )}
                    />
                  </label>
                  <label className="block space-y-1">
                    <span className="text-[11px] text-[var(--text-muted)]">
                      电流上限 (A)
                    </span>
                    <input
                      type="number"
                      step="0.5"
                      disabled={!canEditThresholds}
                      readOnly={!canEditThresholds}
                      value={devCurrInput}
                      onChange={(e) => {
                        if (canEditThresholds) setDevCurrInput(e.target.value);
                      }}
                      placeholder={canEditThresholds ? "默认 38" : "机型默认"}
                      data-threshold-curr-input="true"
                      className={cn(
                        "h-8 w-full rounded-lg border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-2.5 font-mono text-xs text-[var(--text-primary)] focus:border-[var(--glass-border-strong)] focus:outline-none",
                        !canEditThresholds &&
                          "cursor-not-allowed bg-[var(--glass-subtle-bg)] text-[var(--text-secondary)]",
                      )}
                    />
                  </label>
                </div>

                <div className="grid grid-cols-2 gap-2">
                  <label className="block space-y-1">
                    <span className="text-[11px] text-[var(--text-muted)]">
                      转速下限 (RPM，可选)
                    </span>
                    <input
                      type="number"
                      step="50"
                      disabled={!canEditThresholds}
                      readOnly={!canEditThresholds}
                      value={devRpmMinInput}
                      onChange={(e) => {
                        if (canEditThresholds) setDevRpmMinInput(e.target.value);
                      }}
                      placeholder={canEditThresholds ? "留空不限" : "机型默认"}
                      data-threshold-rpm-min-input="true"
                      className={cn(
                        "h-8 w-full rounded-lg border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-2.5 font-mono text-xs text-[var(--text-primary)] focus:border-[var(--glass-border-strong)] focus:outline-none",
                        !canEditThresholds &&
                          "cursor-not-allowed bg-[var(--glass-subtle-bg)] text-[var(--text-secondary)]",
                      )}
                    />
                  </label>
                  <label className="block space-y-1">
                    <span className="text-[11px] text-[var(--text-muted)]">
                      转速上限 (RPM，可选)
                    </span>
                    <input
                      type="number"
                      step="50"
                      disabled={!canEditThresholds}
                      readOnly={!canEditThresholds}
                      value={devRpmMaxInput}
                      onChange={(e) => {
                        if (canEditThresholds) setDevRpmMaxInput(e.target.value);
                      }}
                      placeholder={canEditThresholds ? "留空不限" : "机型默认"}
                      data-threshold-rpm-max-input="true"
                      className={cn(
                        "h-8 w-full rounded-lg border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-2.5 font-mono text-xs text-[var(--text-primary)] focus:border-[var(--glass-border-strong)] focus:outline-none",
                        !canEditThresholds &&
                          "cursor-not-allowed bg-[var(--glass-subtle-bg)] text-[var(--text-secondary)]",
                      )}
                    />
                  </label>
                </div>
              </div>
            </div>

            {/* Collapsible Custom MQTT Topic */}
            <div className="border-t border-[var(--glass-hairline)] pt-3">
              <button
                type="button"
                onClick={() => setDevAdvancedOpen((v) => !v)}
                className="flex w-full items-center justify-between text-xs font-medium text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
              >
                <span>自定义 MQTT Topic（可选）</span>
                <ChevronDown
                  className={cn(
                    "h-3.5 w-3.5 transition-transform",
                    devAdvancedOpen && "rotate-180",
                  )}
                />
              </button>

              <AnimatePresence initial={false}>
                {devAdvancedOpen && (
                  <motion.div
                    initial={{ opacity: 0, height: 0 }}
                    animate={{ opacity: 1, height: "auto" }}
                    exit={{ opacity: 0, height: 0 }}
                    transition={{ duration: 0.16 }}
                    className="overflow-hidden"
                  >
                    <div className="mt-2.5">
                      <label className="block space-y-1">
                        <span className="text-[11px] text-[var(--text-muted)]">
                          MQTT 主题路径（留空自动按产线与设备编号生成）
                        </span>
                        <input
                          type="text"
                          value={devTopicInput}
                          onChange={(e) => setDevTopicInput(e.target.value)}
                          placeholder="factory/line-c/sensor-custom-01/telemetry"
                          className="h-8 w-full rounded-lg border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-2.5 font-mono text-[11.5px] text-[var(--text-primary)] focus:border-[var(--glass-border-strong)] focus:outline-none"
                        />
                      </label>
                    </div>
                  </motion.div>
                )}
              </AnimatePresence>
            </div>
          </div>

          <DialogFooter>
            <RippleButton
              variant="glass"
              size="sm"
              disabled={savingDevice}
              onClick={() => setDeviceModalMode(null)}
            >
              取消
            </RippleButton>
            <RippleButton
              variant="apple"
              size="sm"
              disabled={savingDevice}
              data-dev-submit-btn="true"
              onClick={() => void handleSaveDevice()}
            >
              {savingDevice ? (
                <>
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  <span>保存中…</span>
                </>
              ) : deviceModalMode === "create" ? (
                <span>确认添加</span>
              ) : (
                <span>保存修改</span>
              )}
            </RippleButton>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Dialog 3: Device Connection Credentials & Real HTTP Live Test */}
      <Dialog
        open={connModalOpen}
        onOpenChange={(open) => {
          if (!open) {
            closeConnectionModal();
          }
        }}
      >
        <DialogContent
          data-connection-modal="true"
          className="max-h-[90vh] max-w-[660px] overflow-y-auto"
        >
          <DialogHeader>
            <DialogTitle className="flex flex-wrap items-center gap-2">
              <span>接入凭证与协议实测</span>
              {connData && (
                <span className="font-mono text-xs font-normal text-[var(--text-muted)]">
                  {connData.device_id} · {connData.line_id}
                </span>
              )}
            </DialogTitle>
            <DialogDescription>
              {connDeviceName} — 使用以下凭证通过 HTTP Push 或 MQTT 直接向平台推送真实遥测数据。
            </DialogDescription>
          </DialogHeader>

          {connLoading || !connData ? (
            <div className="mt-5 space-y-3">
              <Skeleton className="h-12 rounded-xl" />
              <Skeleton className="h-28 rounded-xl" />
              <Skeleton className="h-32 rounded-xl" />
            </div>
          ) : (
            <div className="mt-4 space-y-5">
              {/* Credentials Grid */}
              <div className="space-y-2.5 rounded-2xl border border-[var(--glass-hairline)] bg-[var(--glass-subtle-bg)] p-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-[11px] font-medium text-[var(--text-muted)]">
                    HTTP 推送端点
                  </span>
                  <button
                    type="button"
                    onClick={() =>
                      void copyText("http-url", connData.http_ingest_url, "HTTP 端点")
                    }
                    className="inline-flex items-center gap-1 text-[11px] text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
                  >
                    {copiedKey === "http-url" ? (
                      <Check className="h-3 w-3 text-emerald-500" />
                    ) : (
                      <Copy className="h-3 w-3" />
                    )}
                    <span>复制</span>
                  </button>
                </div>
                <div className="truncate rounded-lg border border-[var(--glass-hairline)] bg-[var(--glass-code-bg)] px-3 py-1.5 font-mono text-[11.5px] text-[var(--text-primary)]">
                  POST {connData.http_ingest_url}
                </div>

                <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
                  <span className="text-[11px] font-medium text-[var(--text-muted)]">
                    设备专属凭证 (X-Device-Token)
                  </span>
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      onClick={() => setShowToken((v) => !v)}
                      className="inline-flex items-center gap-1 text-[11px] text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
                    >
                      {showToken ? (
                        <EyeOff className="h-3 w-3" />
                      ) : (
                        <Eye className="h-3 w-3" />
                      )}
                      <span>{showToken ? "隐藏" : "显示"}</span>
                    </button>
                    <button
                      type="button"
                      onClick={() =>
                        void copyText(
                          "device-token",
                          connData.ingest_token,
                          "X-Device-Token",
                        )
                      }
                      className="inline-flex items-center gap-1 text-[11px] text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
                    >
                      {copiedKey === "device-token" ? (
                        <Check className="h-3 w-3 text-emerald-500" />
                      ) : (
                        <Copy className="h-3 w-3" />
                      )}
                      <span>复制</span>
                    </button>
                    <button
                      type="button"
                      disabled={rotatingToken}
                      onClick={() => void handleRotateToken()}
                      className="inline-flex items-center gap-1 text-[11px] text-amber-600 dark:text-amber-400 hover:underline cursor-pointer disabled:opacity-45"
                    >
                      <RotateCw
                        className={cn("h-3 w-3", rotatingToken && "animate-spin")}
                      />
                      <span>轮换 Token</span>
                    </button>
                  </div>
                </div>
                <div className="truncate rounded-lg border border-[var(--glass-hairline)] bg-[var(--glass-code-bg)] px-3 py-1.5 font-mono text-[11.5px] text-[var(--text-primary)]">
                  {showToken
                    ? connData.ingest_token
                    : "••••••••••••••••••••••••••••••••"}
                </div>

                <div className="grid grid-cols-1 gap-2 pt-1 sm:grid-cols-2">
                  <div>
                    <span className="block text-[11px] text-[var(--text-muted)]">
                      MQTT Broker
                    </span>
                    <div className="mt-1 truncate rounded-lg border border-[var(--glass-hairline)] bg-[var(--glass-code-bg)] px-2.5 py-1 font-mono text-[11px] text-[var(--text-secondary)]">
                      {connData.mqtt_host}:{connData.mqtt_port}
                    </div>
                  </div>
                  <div>
                    <span className="block text-[11px] text-[var(--text-muted)]">
                      MQTT Topic
                    </span>
                    <div className="mt-1 truncate rounded-lg border border-[var(--glass-hairline)] bg-[var(--glass-code-bg)] px-2.5 py-1 font-mono text-[11px] text-[var(--text-secondary)]">
                      {connData.mqtt_topic}
                    </div>
                  </div>
                </div>
              </div>

              {/* Ready-to-run Examples */}
              <div className="space-y-2">
                <div className="flex items-center justify-between gap-2">
                  <div className="inline-flex items-center gap-0.5 rounded-full bg-[var(--glass-pill-bg)] p-0.5">
                    {(
                      [
                        { id: "curl", label: "curl (HTTP)" },
                        { id: "python", label: "Python (HTTP)" },
                        { id: "mqtt", label: "mosquitto_pub (MQTT)" },
                      ] as const
                    ).map((t) => (
                      <button
                        key={t.id}
                        type="button"
                        onClick={() => setSnippetTab(t.id)}
                        className={cn(
                          "rounded-full px-2.5 py-1 font-mono text-[11px] transition-colors cursor-pointer",
                          snippetTab === t.id
                            ? "liquid-pill-active text-[var(--text-primary)]"
                            : "text-[var(--text-muted)] hover:text-[var(--text-primary)]",
                        )}
                      >
                        {t.label}
                      </button>
                    ))}
                  </div>

                  <button
                    type="button"
                    onClick={() =>
                      void copyText(
                        "snippet",
                        activeSnippet,
                        snippetHasToken ? "含 Token 示例命令" : "示例命令",
                      )
                    }
                    className="inline-flex items-center gap-1 rounded-full border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] px-2.5 py-1 text-[11px] text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
                  >
                    {copiedKey === "snippet" ? (
                      <Check className="h-3 w-3 text-emerald-500" />
                    ) : (
                      <Copy className="h-3 w-3" />
                    )}
                    <span>{snippetHasToken ? "复制含 Token 命令" : "复制命令"}</span>
                  </button>
                </div>

                <pre
                  data-snippet-preview="true"
                  className="m-0 max-h-36 overflow-auto rounded-xl border border-[var(--glass-hairline)] bg-[var(--glass-code-bg)] p-3 font-mono text-[11px] leading-relaxed text-[var(--text-secondary)]"
                >
                  {displayedSnippet}
                </pre>
              </div>

              {/* Interactive Real HTTP Telemetry Test Panel */}
              <div
                data-http-live-test-panel="true"
                className="space-y-3 rounded-2xl border border-[var(--glass-border)] bg-[var(--glass-subtle-bg)] p-4"
              >
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0">
                    <div className="flex items-center gap-2">
                      <span className="text-xs font-semibold text-[var(--text-primary)]">
                        实时发送一帧真实 HTTP 遥测数据
                      </span>
                      <Badge variant={connData.protocol === "http" ? "violet" : "info"}>
                        {connData.protocol.toUpperCase()}
                      </Badge>
                    </div>
                    <div className="mt-1 text-[11px] text-[var(--text-muted)]">
                      浏览器直接携带 <code className="font-mono">X-Device-Token</code> 调用{" "}
                      <code className="font-mono">POST /api/ingest/http/{connData.device_id}</code>
                    </div>
                  </div>
                </div>

                <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
                  <label className="block space-y-1">
                    <span className="text-[11px] text-[var(--text-muted)]">温度 (°C)</span>
                    <input
                      type="number"
                      step="0.1"
                      value={testTemp}
                      onChange={(e) => setTestTemp(e.target.value)}
                      data-test-temp-input="true"
                      className="h-8 w-full rounded-lg border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-2.5 font-mono text-xs text-[var(--text-primary)] focus:outline-none"
                    />
                  </label>
                  <label className="block space-y-1">
                    <span className="text-[11px] text-[var(--text-muted)]">振动 (mm/s)</span>
                    <input
                      type="number"
                      step="0.1"
                      value={testVib}
                      onChange={(e) => setTestVib(e.target.value)}
                      data-test-vib-input="true"
                      className="h-8 w-full rounded-lg border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-2.5 font-mono text-xs text-[var(--text-primary)] focus:outline-none"
                    />
                  </label>
                  <label className="block space-y-1">
                    <span className="text-[11px] text-[var(--text-muted)]">电流 (A)</span>
                    <input
                      type="number"
                      step="0.1"
                      value={testCurr}
                      onChange={(e) => setTestCurr(e.target.value)}
                      data-test-curr-input="true"
                      className="h-8 w-full rounded-lg border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-2.5 font-mono text-xs text-[var(--text-primary)] focus:outline-none"
                    />
                  </label>
                  <label className="block space-y-1">
                    <span className="text-[11px] text-[var(--text-muted)]">转速 (RPM)</span>
                    <input
                      type="number"
                      step="10"
                      value={testRpm}
                      onChange={(e) => setTestRpm(e.target.value)}
                      data-test-rpm-input="true"
                      className="h-8 w-full rounded-lg border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-2.5 font-mono text-xs text-[var(--text-primary)] focus:outline-none"
                    />
                  </label>
                </div>

                {/* Track A Auto-Discovery Extension Fields */}
                <div
                  data-http-extra-fields-section="true"
                  className="space-y-2 border-t border-[var(--glass-hairline)] pt-3"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="text-[11px] font-medium text-[var(--text-secondary)]">
                      附加扩展字段（自动发现测试 · 可选）
                    </span>
                    <div className="flex items-center gap-2">
                      <button
                        type="button"
                        data-preset-extra-oil="true"
                        onClick={handleFillOilPressurePreset}
                        className="text-[11px] text-sky-600 dark:text-sky-400 hover:underline cursor-pointer"
                      >
                        + 填入液压油压 (oil_pressure = 4.8)
                      </button>
                      <button
                        type="button"
                        data-add-extra-field-btn="true"
                        onClick={() => handleAddExtraField()}
                        className="inline-flex items-center gap-1 rounded-full border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] px-2 py-0.5 text-[11px] text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
                      >
                        <Plus className="h-3 w-3" />
                        <span>添加字段</span>
                      </button>
                    </div>
                  </div>

                  {testExtraFields.length > 0 && (
                    <div className="space-y-1.5">
                      {testExtraFields.map((row, idx) => (
                        <div
                          key={row.id}
                          data-extra-field-row={idx}
                          className="grid grid-cols-[1fr_110px_28px] items-center gap-2"
                        >
                          <input
                            type="text"
                            maxLength={48}
                            value={row.key}
                            onChange={(e) =>
                              handleUpdateExtraField(row.id, "key", e.target.value)
                            }
                            placeholder="字段键名，如 oil_pressure"
                            data-extra-key-input={idx}
                            className="h-8 w-full rounded-lg border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-2.5 font-mono text-xs text-[var(--text-primary)] placeholder:font-sans focus:outline-none"
                          />
                          <input
                            type="number"
                            step="any"
                            value={row.value}
                            onChange={(e) =>
                              handleUpdateExtraField(row.id, "value", e.target.value)
                            }
                            placeholder="数值"
                            data-extra-val-input={idx}
                            className="h-8 w-full rounded-lg border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-2.5 font-mono text-xs text-[var(--text-primary)] placeholder:font-sans focus:outline-none"
                          />
                          <button
                            type="button"
                            aria-label="移除扩展字段"
                            onClick={() => handleRemoveExtraField(row.id)}
                            className="flex h-7 w-7 items-center justify-center rounded-full text-[var(--text-muted)] hover:bg-[var(--surface-hover)] hover:text-[var(--text-primary)] cursor-pointer"
                          >
                            <X className="h-3.5 w-3.5" />
                          </button>
                        </div>
                      ))}
                    </div>
                  )}
                </div>

                <div className="flex flex-wrap items-center justify-between gap-2">
                  <RippleButton
                    variant="apple"
                    size="sm"
                    disabled={sendingTest}
                    data-send-http-test-btn="true"
                    onClick={() => void handleSendTestHttpFrame()}
                  >
                    {sendingTest ? (
                      <>
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        <span>推送入库中…</span>
                      </>
                    ) : (
                      <>
                        <Send className="h-3.5 w-3.5" />
                        <span>发送真实 HTTP 测试数据</span>
                      </>
                    )}
                  </RippleButton>

                  <button
                    type="button"
                    onClick={() => {
                      setTestTemp("88.6");
                      setTestVib("8.9");
                      setTestCurr("44.2");
                      setTestRpm("2650");
                    }}
                    className="text-[11px] text-[var(--text-muted)] hover:text-[var(--text-primary)] cursor-pointer"
                  >
                    填入超温超振样例
                  </button>
                </div>

                {testError && (
                  <div className="rounded-xl border border-[var(--semantic-danger-border)] bg-[var(--semantic-danger-soft)] px-3 py-2 text-xs text-rose-700 dark:text-rose-200">
                    {testError}
                  </div>
                )}

                {testReceipt && (
                  <div
                    data-http-test-receipt="true"
                    className="space-y-2.5 rounded-xl border border-[var(--semantic-ok-border)] bg-[var(--semantic-ok-soft)] p-3.5 text-xs"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-medium text-emerald-800 dark:text-emerald-200">
                        入库成功回执 · Telemetry #{testReceipt.telemetry_record_id}
                      </span>
                      <Badge variant={testReceipt.is_anomaly ? "warn" : "ok"}>
                        {testReceipt.is_anomaly ? "触发异常评估" : "指标正常"}
                      </Badge>
                    </div>
                    <div className="grid grid-cols-3 gap-2 font-mono text-[11px] tabular-nums text-[var(--text-primary)]">
                      <div>健康分：{testReceipt.health_score.toFixed(1)}</div>
                      <div>设备状态：{testReceipt.device_status}</div>
                      <div>
                        告警变更：+{testReceipt.alerts_created.length} / ~
                        {testReceipt.alerts_updated.length}
                      </div>
                    </div>
                    <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
                      <span className="text-[11px] text-emerald-700/90 dark:text-emerald-300/90">
                        {lastSentExtraCount > 0
                          ? `已携带 ${lastSentExtraCount} 项扩展字段 · 未注册字段已自动发现为物模型指标`
                          : "数据已实时写入遥测时序库"}
                      </span>
                      <div className="flex items-center gap-2">
                        {lastSentExtraCount > 0 && (
                          <RippleButton
                            variant="glass"
                            size="xs"
                            data-open-metrics-after-test="true"
                            onClick={() => {
                              const targetDev = connData.device_id;
                              const targetLine = connData.line_id;
                              const targetName = connDeviceName || targetDev;
                              closeConnectionModal();
                              setMetricsModalDevice({
                                device_id: targetDev,
                                name: targetName,
                                line_id: targetLine,
                              });
                            }}
                          >
                            <SlidersHorizontal className="h-3 w-3" />
                            <span>查看物模型指标</span>
                          </RippleButton>
                        )}
                        <RippleButton
                          variant="apple"
                          size="xs"
                          data-jump-monitor-after-test="true"
                          onClick={() => {
                            const targetLine = connData.line_id;
                            const targetDev = connData.device_id;
                            closeConnectionModal();
                            onJumpToMonitor(targetLine, targetDev);
                          }}
                        >
                          <span>去设备监控看曲线</span>
                          <ArrowRight className="h-3 w-3" />
                        </RippleButton>
                      </div>
                    </div>
                  </div>
                )}
              </div>
            </div>
          )}
        </DialogContent>
      </Dialog>

      {/* Dialog 4: Delete Line Confirm */}
      <Dialog
        open={deleteLineTarget !== null}
        onOpenChange={(open) => {
          if (!open && !deletingLine) setDeleteLineTarget(null);
        }}
      >
        <DialogContent className="max-w-[420px]">
          <DialogHeader>
            <DialogTitle>确认删除产线？</DialogTitle>
            <DialogDescription>
              即将删除产线{" "}
              <strong className="font-mono text-[var(--text-primary)]">
                {deleteLineTarget?.line_id}
              </strong>
              （{deleteLineTarget?.name}）。若产线下仍绑定设备，后端将返回 409 拦截。
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <RippleButton
              variant="glass"
              size="sm"
              disabled={deletingLine}
              onClick={() => setDeleteLineTarget(null)}
            >
              取消
            </RippleButton>
            <RippleButton
              variant="danger"
              size="sm"
              disabled={deletingLine}
              onClick={() => void handleDeleteLine()}
            >
              {deletingLine ? "删除中…" : "确认删除"}
            </RippleButton>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Dialog 5: Delete Device Confirm */}
      <Dialog
        open={deleteDeviceTarget !== null}
        onOpenChange={(open) => {
          if (!open && !deletingDevice) setDeleteDeviceTarget(null);
        }}
      >
        <DialogContent className="max-w-[420px]">
          <DialogHeader>
            <DialogTitle>确认删除设备？</DialogTitle>
            <DialogDescription>
              即将永久移除设备{" "}
              <strong className="font-mono text-[var(--text-primary)]">
                {deleteDeviceTarget?.device_id}
              </strong>
              （{deleteDeviceTarget?.name}）及其遥测与凭证记录，此操作不可撤销。
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <RippleButton
              variant="glass"
              size="sm"
              disabled={deletingDevice}
              onClick={() => setDeleteDeviceTarget(null)}
            >
              取消
            </RippleButton>
            <RippleButton
              variant="danger"
              size="sm"
              disabled={deletingDevice}
              onClick={() => void handleDeleteDevice()}
            >
              {deletingDevice ? "删除中…" : "确认删除"}
            </RippleButton>
          </DialogFooter>
        </DialogContent>
      </Dialog>
      {/* Dialog 6: Dual-Track Device Thing-Model Metrics Configuration Sheet */}
      <ThingModelModal
        open={metricsModalDevice !== null}
        onOpenChange={(open) => {
          if (!open) setMetricsModalDevice(null);
        }}
        device={metricsModalDevice}
        userRole={userRole}
        onMetricsChanged={() => void loadAll(false)}
        onJumpToMonitor={onJumpToMonitor}
      />
    </div>
  );
}
