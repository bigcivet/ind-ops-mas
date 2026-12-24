import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ChangeEvent,
  type DragEvent,
  type FormEvent,
} from "react";
import { motion, useReducedMotion } from "motion/react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import {
  AlertTriangle,
  BookOpen,
  FileCode2,
  FileText,
  FileType2,
  FilterX,
  Layers,
  Loader2,
  Lock,
  Pencil,
  Plus,
  RefreshCw,
  Search,
  Sparkles,
  Trash2,
  Upload,
  X,
} from "lucide-react";
import { toast } from "sonner";
import { ApiClientError, apiClient, isAbortError } from "../api/client";
import { APPLE_EASE, APPLE_SPRING, appleStaggerDelay } from "../lib/motion";
import { cn, formatDateTime } from "../lib/utils";
import type {
  DeviceItem,
  KnowledgeDocDetail,
  KnowledgeDocSummary,
  KnowledgeFileFormat,
  KnowledgeScopeType,
  KnowledgeSearchResult,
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
import { Switch } from "./ui/switch";

interface KnowledgeViewProps {
  userRole: UserRole;
  knowledgeMcpEnabled?: boolean;
  initialDeviceId?: string | null;
  initialFilterSeq?: number;
  onClearInitialDevice?: () => void;
  onJumpToMcp?: () => void;
}

type ScopeFilterTab = "all" | "device" | "line_or_type" | "global_custom" | "builtin";

const MAX_UPLOAD_BYTES = 10 * 1024 * 1024;
const ALLOWED_EXTENSIONS = new Set([".pdf", ".docx", ".md", ".txt"]);

const DEVICE_TYPE_PRESETS = [
  "cnc_machine",
  "air_compressor",
  "conveyor_drive",
  "induction_motor",
  "hydraulic_pump",
  "welding_robot",
] as const;

const FORMAT_META: Record<
  KnowledgeFileFormat,
  { label: string; className: string; icon: typeof FileText }
> = {
  pdf: {
    label: "PDF",
    className:
      "border-rose-500/25 bg-rose-500/10 text-rose-700 dark:text-rose-300",
    icon: FileType2,
  },
  docx: {
    label: "DOCX",
    className:
      "border-sky-500/25 bg-sky-500/10 text-sky-700 dark:text-sky-300",
    icon: FileText,
  },
  md: {
    label: "MD",
    className:
      "border-violet-500/25 bg-violet-500/10 text-violet-700 dark:text-violet-300",
    icon: FileCode2,
  },
  txt: {
    label: "TXT",
    className:
      "border-[var(--glass-border)] bg-[var(--glass-pill-bg)] text-[var(--text-secondary)]",
    icon: FileText,
  },
};

const SCOPE_STYLE: Record<string, string> = {
  device:
    "border-emerald-500/30 bg-emerald-500/12 text-emerald-700 dark:text-emerald-300",
  line: "border-sky-500/30 bg-sky-500/12 text-sky-700 dark:text-sky-300",
  device_type:
    "border-violet-500/30 bg-violet-500/12 text-violet-700 dark:text-violet-300",
  global:
    "border-amber-500/25 bg-amber-500/10 text-amber-700 dark:text-amber-300",
  builtin:
    "border-[var(--glass-border)] bg-[var(--glass-pill-bg)] text-[var(--text-muted)]",
};

function getOwn<T>(
  map: Record<string, T>,
  key: string | null | undefined,
): T | undefined {
  if (!key) return undefined;
  return Object.prototype.hasOwnProperty.call(map, key) ? map[key] : undefined;
}

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return "0 B";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function getFileExtension(name: string): string {
  const idx = name.lastIndexOf(".");
  return idx >= 0 ? name.slice(idx).toLowerCase() : "";
}

function validateUploadFile(file: File): string | null {
  const ext = getFileExtension(file.name);
  if (!ALLOWED_EXTENSIONS.has(ext)) {
    return `不支持的文件格式（${ext || "无扩展名"}），仅支持 .pdf / .docx / .md / .txt 手册文件。`;
  }
  if (file.size <= 0) {
    return "上传文件内容为空，请选择有效的维修手册文件。";
  }
  if (file.size > MAX_UPLOAD_BYTES) {
    return `文件大小 ${formatBytes(file.size)} 超过 10 MB 上限，请压缩或拆分后重试。`;
  }
  return null;
}

export function KnowledgeView({
  userRole,
  knowledgeMcpEnabled = true,
  initialDeviceId,
  initialFilterSeq,
  onClearInitialDevice,
  onJumpToMcp,
}: KnowledgeViewProps) {
  const prefersReduced = useReducedMotion();
  const canWrite = userRole === "admin" || userRole === "operator";
  const canDelete = userRole === "admin";

  // Core catalog & reference data
  const [docs, setDocs] = useState<KnowledgeDocSummary[]>([]);
  const [devices, setDevices] = useState<DeviceItem[]>([]);
  const [lines, setLines] = useState<ProductionLineItem[]>([]);
  const [loading, setLoading] = useState<boolean>(true);
  const [refreshing, setRefreshing] = useState<boolean>(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  // Filters
  const [scopeFilter, setScopeFilter] = useState<ScopeFilterTab>("all");
  const [searchQuery, setSearchQuery] = useState<string>("");
  const [deviceFilterId, setDeviceFilterId] = useState<string | null>(
    initialDeviceId ?? null,
  );

  // Per-doc concurrency lock for toggle/edit/delete (sync ref + reactive state)
  const busyDocIdsRef = useRef<Set<string>>(new Set());
  const [busyDocIds, setBusyDocIds] = useState<Record<string, boolean>>({});

  // Upload / Create Dialog
  const [createOpen, setCreateOpen] = useState<boolean>(false);
  const [createTab, setCreateTab] = useState<"upload" | "text">("upload");
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [fileError, setFileError] = useState<string | null>(null);
  const [draggingFile, setDraggingFile] = useState<boolean>(false);
  const [formTitle, setFormTitle] = useState<string>("");
  const [formDesc, setFormDesc] = useState<string>("");
  const [textFormat, setTextFormat] = useState<"md" | "txt">("md");
  const [textContent, setTextContent] = useState<string>("");
  const [formScopeType, setFormScopeType] = useState<KnowledgeScopeType>("global");
  const [formDeviceId, setFormDeviceId] = useState<string>("");
  const [formLineId, setFormLineId] = useState<string>("");
  const [formDeviceType, setFormDeviceType] = useState<string>("cnc_machine");
  const [submittingCreate, setSubmittingCreate] = useState<boolean>(false);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  // Preview Chunks Dialog
  const [previewOpen, setPreviewOpen] = useState<boolean>(false);
  const [previewLoading, setPreviewLoading] = useState<boolean>(false);
  const [previewDoc, setPreviewDoc] = useState<KnowledgeDocDetail | null>(null);
  const [previewSummary, setPreviewSummary] = useState<KnowledgeDocSummary | null>(null);
  const [previewError, setPreviewError] = useState<string | null>(null);

  // Edit Binding Dialog
  const [editTarget, setEditTarget] = useState<KnowledgeDocSummary | null>(null);
  const [editTitle, setEditTitle] = useState<string>("");
  const [editDesc, setEditDesc] = useState<string>("");
  const [editScopeType, setEditScopeType] = useState<KnowledgeScopeType>("global");
  const [editDeviceId, setEditDeviceId] = useState<string>("");
  const [editLineId, setEditLineId] = useState<string>("");
  const [editDeviceType, setEditDeviceType] = useState<string>("");
  const [editActive, setEditActive] = useState<boolean>(true);
  const [savingEdit, setSavingEdit] = useState<boolean>(false);

  // Delete Confirm Dialog
  const [deleteTarget, setDeleteTarget] = useState<KnowledgeDocSummary | null>(null);
  const [deletingDoc, setDeletingDoc] = useState<boolean>(false);

  // Retrieval Test Sandbox Dialog
  const [sandboxOpen, setSandboxOpen] = useState<boolean>(false);
  const [sandboxQuery, setSandboxQuery] = useState<string>("");
  const [sandboxDeviceId, setSandboxDeviceId] = useState<string>("");
  const [sandboxResultDeviceId, setSandboxResultDeviceId] = useState<string>("");
  const [sandboxTopK, setSandboxTopK] = useState<number>(5);
  const [sandboxLoading, setSandboxLoading] = useState<boolean>(false);
  const [sandboxResult, setSandboxResult] = useState<KnowledgeSearchResult | null>(null);
  const [sandboxError, setSandboxError] = useState<{
    code?: string;
    message: string;
  } | null>(null);

  // Abort controllers
  const loadAbortRef = useRef<AbortController | null>(null);
  const previewAbortRef = useRef<AbortController | null>(null);
  const previewActiveIdRef = useRef<string | null>(null);
  const sandboxAbortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    return () => {
      loadAbortRef.current?.abort();
      previewAbortRef.current?.abort();
      sandboxAbortRef.current?.abort();
      previewActiveIdRef.current = null;
    };
  }, []);

  useEffect(() => {
    if (initialDeviceId) {
      setDeviceFilterId(initialDeviceId);
      setScopeFilter("all");
      setSandboxDeviceId(initialDeviceId);
    }
  }, [initialDeviceId, initialFilterSeq]);

  const loadAll = useCallback(async (manual = false) => {
    loadAbortRef.current?.abort();
    const controller = new AbortController();
    loadAbortRef.current = controller;

    if (manual) setRefreshing(true);
    else setLoading(true);
    setErrorMsg(null);

    try {
      const [docsRes, devicesRes, linesRes] = await Promise.all([
        apiClient.listKnowledgeDocs({
          include_builtin: true,
          signal: controller.signal,
        }),
        apiClient
          .listDevices({ signal: controller.signal })
          .catch((err) => {
            if (isAbortError(err)) throw err;
            return null;
          }),
        apiClient
          .listLines({ signal: controller.signal })
          .catch((err) => {
            if (isAbortError(err)) throw err;
            return null;
          }),
      ]);
      if (controller.signal.aborted) return;

      setDocs(docsRes.items);
      if (devicesRes) setDevices(devicesRes.devices);
      if (linesRes) setLines(linesRes.lines);
      if (manual) {
        toast.success(
          `已同步 ${docsRes.total} 份 SOP 手册（${docsRes.active_chunks} 个活跃切片）`,
        );
      }
    } catch (err) {
      if (controller.signal.aborted || isAbortError(err)) return;
      const msg =
        err instanceof ApiClientError
          ? `[${err.errorCode}] ${err.message}`
          : err instanceof Error
            ? err.message
            : "加载知识库手册列表失败";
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

  const deviceTypeOptions = useMemo(() => {
    const set = new Set<string>(DEVICE_TYPE_PRESETS);
    for (const dev of devices) {
      if (dev.device_type && dev.device_type.trim()) {
        set.add(dev.device_type.trim());
      }
    }
    return Array.from(set);
  }, [devices]);

  const filterDeviceObj = useMemo(
    () => devices.find((d) => d.device_id === deviceFilterId) ?? null,
    [deviceFilterId, devices],
  );

  const filteredDocs = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return docs.filter((doc) => {
      if (deviceFilterId) {
        if (doc.scope_type !== "device" || doc.device_id !== deviceFilterId) {
          return false;
        }
      }
      if (scopeFilter === "device") {
        if (doc.scope_type !== "device" || doc.is_builtin) return false;
      } else if (scopeFilter === "line_or_type") {
        if (
          (doc.scope_type !== "line" && doc.scope_type !== "device_type") ||
          doc.is_builtin
        ) {
          return false;
        }
      } else if (scopeFilter === "global_custom") {
        if (doc.scope_type !== "global" || doc.is_builtin) return false;
      } else if (scopeFilter === "builtin") {
        if (!doc.is_builtin) return false;
      }

      if (q) {
        const hay = [
          doc.title,
          doc.filename,
          doc.description,
          doc.scope_label,
          doc.device_id ?? "",
          doc.line_id ?? "",
          doc.device_type ?? "",
          doc.uploaded_by,
        ]
          .join(" ")
          .toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [deviceFilterId, docs, scopeFilter, searchQuery]);

  const summaryStats = useMemo(() => {
    let builtinCount = 0;
    let activeChunks = 0;
    for (const doc of docs) {
      if (doc.is_builtin) builtinCount += 1;
      if (doc.is_active) activeChunks += Math.max(0, doc.chunk_count || 0);
    }
    return {
      total: docs.length,
      customCount: Math.max(0, docs.length - builtinCount),
      builtinCount,
      activeChunks: Math.max(0, activeChunks),
    };
  }, [docs]);

  const setDocBusy = (docId: string, busy: boolean) => {
    if (busy) busyDocIdsRef.current.add(docId);
    else busyDocIdsRef.current.delete(docId);
    setBusyDocIds((prev) => {
      if (busy) return { ...prev, [docId]: true };
      const next = { ...prev };
      delete next[docId];
      return next;
    });
  };

  // --- Create / Upload Modal ---
  const openCreateModal = (preset?: {
    tab?: "upload" | "text";
    scopeType?: KnowledgeScopeType;
    deviceId?: string;
  }) => {
    setCreateTab(preset?.tab ?? "upload");
    setSelectedFile(null);
    setFileError(null);
    setDraggingFile(false);
    setFormTitle("");
    setFormDesc("");
    setTextFormat("md");
    setTextContent("");

    const targetDev = preset?.deviceId ?? deviceFilterId ?? devices[0]?.device_id ?? "";
    const targetScope: KnowledgeScopeType =
      preset?.scopeType ?? (deviceFilterId ? "device" : "global");

    setFormScopeType(targetScope);
    setFormDeviceId(targetDev);
    setFormLineId(lines[0]?.line_id ?? "");
    setFormDeviceType(deviceTypeOptions[0] ?? "cnc_machine");
    setCreateOpen(true);
  };

  const acceptCandidateFile = (file: File | null) => {
    if (!file) return;
    const validationErr = validateUploadFile(file);
    if (validationErr) {
      setSelectedFile(null);
      setFileError(validationErr);
      toast.warning(validationErr);
      return;
    }
    setSelectedFile(file);
    setFileError(null);
  };

  const handleFileInputChange = (e: ChangeEvent<HTMLInputElement>) => {
    if (submittingCreate) {
      e.target.value = "";
      return;
    }
    const file = e.target.files?.[0] ?? null;
    acceptCandidateFile(file);
    e.target.value = "";
  };

  const handleDropFile = (e: DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    e.stopPropagation();
    setDraggingFile(false);
    if (submittingCreate) return;
    const file = e.dataTransfer.files?.[0] ?? null;
    acceptCandidateFile(file);
  };

  const validateScopeSelection = (
    scopeType: KnowledgeScopeType,
    devId: string,
    lineId: string,
    devType: string,
  ): string | null => {
    if (scopeType === "device" && !devId.trim()) {
      return "请选择要绑定的目标设备。";
    }
    if (scopeType === "line" && !lineId.trim()) {
      return "请选择要绑定的目标产线。";
    }
    if (scopeType === "device_type" && !devType.trim()) {
      return "请选择或输入目标机型（device_type）。";
    }
    return null;
  };

  const handleCreateSubmit = async () => {
    if (submittingCreate) return;

    const scopeErr = validateScopeSelection(
      formScopeType,
      formDeviceId,
      formLineId,
      formDeviceType,
    );
    if (scopeErr) {
      toast.warning(scopeErr);
      return;
    }

    if (createTab === "upload") {
      if (!selectedFile) {
        setFileError("请先选择或拖拽一份 .pdf / .docx / .md / .txt 手册文件。");
        toast.warning("请先选择要上传的手册文件。");
        return;
      }
      const validationErr = validateUploadFile(selectedFile);
      if (validationErr) {
        setFileError(validationErr);
        toast.warning(validationErr);
        return;
      }
      const trimmedTitle = formTitle.trim();
      if (trimmedTitle && (trimmedTitle.length < 2 || trimmedTitle.length > 200)) {
        toast.warning("自定义手册标题长度需在 2 至 200 个字符之间。");
        return;
      }

      setSubmittingCreate(true);
      try {
        const created = await apiClient.uploadKnowledgeDoc({
          file: selectedFile,
          title: trimmedTitle || undefined,
          scope_type: formScopeType,
          device_id: formScopeType === "device" ? formDeviceId.trim() : null,
          line_id: formScopeType === "line" ? formLineId.trim() : null,
          device_type:
            formScopeType === "device_type" ? formDeviceType.trim() : null,
          description: formDesc.trim(),
        });
        setCreateOpen(false);
        toast.success("已切片入库并热重载索引，多智能体立即可引用", {
          description: `${created.title} · ${created.chunk_count} 个切片（${created.scope_label}）`,
        });
        await loadAll(false);
      } catch (err) {
        if (err instanceof ApiClientError) {
          toast.error(`[${err.errorCode}] ${err.message}`);
        } else {
          toast.error("上传手册失败");
        }
      } finally {
        setSubmittingCreate(false);
      }
      return;
    }

    // Tab 2: Online text / markdown paste
    const trimmedTitle = formTitle.trim();
    const trimmedContent = textContent.trim();
    if (trimmedTitle.length < 2 || trimmedTitle.length > 200) {
      toast.warning("请填写 2 至 200 个字符的手册标题。");
      return;
    }
    if (!trimmedContent) {
      toast.warning("请填写或粘贴维修手册正文内容。");
      return;
    }

    setSubmittingCreate(true);
    try {
      const created = await apiClient.createKnowledgeDocText({
        title: trimmedTitle,
        content: trimmedContent,
        file_format: textFormat,
        scope_type: formScopeType,
        device_id: formScopeType === "device" ? formDeviceId.trim() : null,
        line_id: formScopeType === "line" ? formLineId.trim() : null,
        device_type:
          formScopeType === "device_type" ? formDeviceType.trim() : null,
        description: formDesc.trim(),
      });
      setCreateOpen(false);
      toast.success("已切片入库并热重载索引，多智能体立即可引用", {
        description: `${created.title} · ${created.chunk_count} 个切片（${created.scope_label}）`,
      });
      await loadAll(false);
    } catch (err) {
      if (err instanceof ApiClientError) {
        toast.error(`[${err.errorCode}] ${err.message}`);
      } else {
        toast.error("保存手册失败");
      }
    } finally {
      setSubmittingCreate(false);
    }
  };

  // --- Preview Chunks Modal ---
  const closePreviewModal = useCallback(() => {
    previewAbortRef.current?.abort();
    previewAbortRef.current = null;
    previewActiveIdRef.current = null;
    setPreviewOpen(false);
    setPreviewLoading(false);
    setPreviewError(null);
  }, []);

  const openPreviewModal = async (doc: KnowledgeDocSummary) => {
    previewAbortRef.current?.abort();
    const controller = new AbortController();
    previewAbortRef.current = controller;
    previewActiveIdRef.current = doc.doc_id;

    setPreviewSummary(doc);
    setPreviewDoc(null);
    setPreviewError(null);
    setPreviewLoading(true);
    setPreviewOpen(true);

    try {
      const detail = await apiClient.getKnowledgeDoc(doc.doc_id, {
        signal: controller.signal,
      });
      if (
        !controller.signal.aborted &&
        previewActiveIdRef.current === doc.doc_id
      ) {
        setPreviewDoc(detail);
      }
    } catch (err) {
      if (controller.signal.aborted || isAbortError(err)) return;
      const msg =
        err instanceof ApiClientError
          ? `[${err.errorCode}] ${err.message}`
          : "加载手册切片详情失败";
      setPreviewError(msg);
      toast.error(msg);
    } finally {
      if (previewAbortRef.current === controller) {
        previewAbortRef.current = null;
      }
      if (!controller.signal.aborted) {
        setPreviewLoading(false);
      }
    }
  };

  // --- Toggle Active Switch (Per-Doc Concurrency Lock) ---
  const handleToggleActive = async (doc: KnowledgeDocSummary, nextActive: boolean) => {
    if (!canWrite || doc.is_builtin || busyDocIdsRef.current.has(doc.doc_id)) return;
    setDocBusy(doc.doc_id, true);
    try {
      const updated = await apiClient.updateKnowledgeDoc(doc.doc_id, {
        is_active: nextActive,
      });
      setDocs((prev) =>
        prev.map((item) => (item.doc_id === updated.doc_id ? updated : item)),
      );
      toast.success(
        nextActive
          ? `已启用「${updated.title}」并热重载检索索引`
          : `已停用「${updated.title}」（不再参与多智能体检索）`,
      );
    } catch (err) {
      if (err instanceof ApiClientError) {
        toast.error(`[${err.errorCode}] ${err.message}`);
      } else {
        toast.error("更新手册启用状态失败");
      }
    } finally {
      setDocBusy(doc.doc_id, false);
    }
  };

  // --- Edit Scope & Metadata Modal ---
  const openEditModal = (doc: KnowledgeDocSummary) => {
    if (!canWrite || doc.is_builtin) return;
    setEditTarget(doc);
    setEditTitle(doc.title);
    setEditDesc(doc.description);
    setEditScopeType(doc.scope_type);
    setEditDeviceId(doc.device_id ?? devices[0]?.device_id ?? "");
    setEditLineId(doc.line_id ?? lines[0]?.line_id ?? "");
    setEditDeviceType(doc.device_type ?? deviceTypeOptions[0] ?? "cnc_machine");
    setEditActive(doc.is_active);
  };

  const handleSaveEdit = async () => {
    if (!editTarget || savingEdit || busyDocIdsRef.current.has(editTarget.doc_id)) return;
    const trimmedTitle = editTitle.trim();
    if (trimmedTitle.length < 2 || trimmedTitle.length > 200) {
      toast.warning("手册标题长度需在 2 至 200 个字符之间。");
      return;
    }
    const scopeErr = validateScopeSelection(
      editScopeType,
      editDeviceId,
      editLineId,
      editDeviceType,
    );
    if (scopeErr) {
      toast.warning(scopeErr);
      return;
    }

    setSavingEdit(true);
    setDocBusy(editTarget.doc_id, true);
    try {
      const updated = await apiClient.updateKnowledgeDoc(editTarget.doc_id, {
        title: trimmedTitle,
        description: editDesc.trim(),
        scope_type: editScopeType,
        device_id: editScopeType === "device" ? editDeviceId.trim() : null,
        line_id: editScopeType === "line" ? editLineId.trim() : null,
        device_type: editScopeType === "device_type" ? editDeviceType.trim() : null,
        is_active: editActive,
      });
      setEditTarget(null);
      toast.success(`已更新「${updated.title}」作用域绑定并热重载索引`, {
        description: updated.scope_label,
      });
      await loadAll(false);
    } catch (err) {
      if (err instanceof ApiClientError) {
        toast.error(`[${err.errorCode}] ${err.message}`);
      } else {
        toast.error("更新手册配置失败");
      }
    } finally {
      setSavingEdit(false);
      setDocBusy(editTarget.doc_id, false);
    }
  };

  // --- Delete Confirm ---
  const handleConfirmDelete = async () => {
    if (!deleteTarget || deletingDoc || busyDocIdsRef.current.has(deleteTarget.doc_id)) return;
    setDeletingDoc(true);
    setDocBusy(deleteTarget.doc_id, true);
    try {
      await apiClient.deleteKnowledgeDoc(deleteTarget.doc_id);
      toast.success(`已永久删除「${deleteTarget.title}」并重建索引`);
      setDeleteTarget(null);
      await loadAll(false);
    } catch (err) {
      if (err instanceof ApiClientError) {
        toast.error(`[${err.errorCode}] ${err.message}`);
      } else {
        toast.error("删除手册失败");
      }
    } finally {
      setDeletingDoc(false);
      setDocBusy(deleteTarget.doc_id, false);
    }
  };

  // --- Retrieval Sandbox ---
  const closeSandboxModal = useCallback(() => {
    sandboxAbortRef.current?.abort();
    sandboxAbortRef.current = null;
    setSandboxOpen(false);
    setSandboxLoading(false);
  }, []);

  const openSandboxModal = () => {
    if (!sandboxDeviceId && deviceFilterId) {
      setSandboxDeviceId(deviceFilterId);
    }
    setSandboxError(null);
    setSandboxOpen(true);
  };

  const handleRunSandboxSearch = async (e?: FormEvent) => {
    if (e) e.preventDefault();
    const q = sandboxQuery.trim();
    if (!q) {
      toast.warning("请输入故障现象或故障码关键词后再检索。");
      return;
    }

    const submittedDeviceId = sandboxDeviceId;
    sandboxAbortRef.current?.abort();
    const controller = new AbortController();
    sandboxAbortRef.current = controller;

    setSandboxLoading(true);
    setSandboxError(null);
    try {
      const res = await apiClient.searchKnowledgeDocs(
        {
          query: q,
          device_id: submittedDeviceId || null,
          top_k: sandboxTopK,
        },
        { signal: controller.signal },
      );
      if (controller.signal.aborted) return;
      setSandboxResult(res);
      setSandboxResultDeviceId(submittedDeviceId);
    } catch (err) {
      if (controller.signal.aborted || isAbortError(err)) return;
      if (err instanceof ApiClientError) {
        setSandboxError({ code: err.errorCode, message: err.message });
        toast.error(`[${err.errorCode}] ${err.message}`);
      } else {
        const msg = err instanceof Error ? err.message : "知识库检索失败";
        setSandboxError({ message: msg });
        toast.error(msg);
      }
    } finally {
      if (sandboxAbortRef.current === controller) {
        sandboxAbortRef.current = null;
      }
      if (!controller.signal.aborted) {
        setSandboxLoading(false);
      }
    }
  };

  const renderScopeSelector = (
    scopeType: KnowledgeScopeType,
    onScopeChange: (next: KnowledgeScopeType) => void,
    devId: string,
    onDevChange: (next: string) => void,
    lineId: string,
    onLineChange: (next: string) => void,
    devType: string,
    onDevTypeChange: (next: string) => void,
    prefix: "create" | "edit",
  ) => (
    <div className="space-y-3 rounded-2xl border border-[var(--glass-hairline)] bg-[var(--glass-subtle-bg)] p-3.5">
      <div className="flex items-center justify-between gap-2">
        <span className="text-xs font-medium text-[var(--text-primary)]">
          三级防串台作用域绑定 *
        </span>
        <span className="text-[10.5px] text-[var(--text-muted)]">
          设备专属 &gt; 产线/机型 &gt; 全厂通用
        </span>
      </div>

      <div className="grid grid-cols-2 gap-1.5 sm:grid-cols-4">
        {(
          [
            { id: "device", label: "设备专属" },
            { id: "line", label: "产线级" },
            { id: "device_type", label: "机型级" },
            { id: "global", label: "全厂通用" },
          ] as const
        ).map((opt) => {
          const active = scopeType === opt.id;
          return (
            <button
              key={opt.id}
              type="button"
              data-kb-scope-opt={`${prefix}-${opt.id}`}
              onClick={() => onScopeChange(opt.id)}
              className={cn(
                "rounded-xl border px-2.5 py-1.5 text-xs font-medium transition-colors cursor-pointer",
                active
                  ? "border-[var(--glass-border-strong)] bg-[var(--surface-hover)] text-[var(--text-primary)] shadow-sm"
                  : "border-transparent bg-transparent text-[var(--text-muted)] hover:bg-[var(--glass-pill-bg)] hover:text-[var(--text-primary)]",
              )}
            >
              {opt.label}
            </button>
          );
        })}
      </div>

      {scopeType === "device" && (
        <label className="block space-y-1.5">
          <span className="text-[11px] font-medium text-[var(--text-secondary)]">
            绑定目标设备（其他设备检索时严格隔离，绝不串台）
          </span>
          <select
            value={devId}
            onChange={(e) => onDevChange(e.target.value)}
            data-kb-device-select={prefix}
            className="h-9 w-full rounded-xl border border-[var(--glass-border)] bg-[var(--surface-input)] px-3 font-mono text-xs text-[var(--text-primary)] focus:border-[var(--glass-border-strong)] focus:outline-none"
          >
            {devices.length === 0 ? (
              <option value="">暂无可用设备</option>
            ) : (
              devices.map((d) => (
                <option key={d.device_id} value={d.device_id}>
                  {d.device_id} — {d.name} ({d.line_id})
                </option>
              ))
            )}
          </select>
        </label>
      )}

      {scopeType === "line" && (
        <label className="block space-y-1.5">
          <span className="text-[11px] font-medium text-[var(--text-secondary)]">
            绑定目标产线（仅该产线下设备可命中）
          </span>
          <select
            value={lineId}
            onChange={(e) => onLineChange(e.target.value)}
            data-kb-line-select={prefix}
            className="h-9 w-full rounded-xl border border-[var(--glass-border)] bg-[var(--surface-input)] px-3 font-mono text-xs text-[var(--text-primary)] focus:border-[var(--glass-border-strong)] focus:outline-none"
          >
            {lines.length === 0 ? (
              <option value="">暂无可用产线</option>
            ) : (
              lines.map((l) => (
                <option key={l.line_id} value={l.line_id}>
                  {l.line_id} — {l.name}
                </option>
              ))
            )}
          </select>
        </label>
      )}

      {scopeType === "device_type" && (
        <div className="space-y-2">
          <label className="block space-y-1.5">
            <span className="text-[11px] font-medium text-[var(--text-secondary)]">
              绑定目标机型（同机型所有设备共享，可快捷选择或自定义输入）
            </span>
            <input
              type="text"
              maxLength={64}
              value={devType}
              onChange={(e) => onDevTypeChange(e.target.value)}
              placeholder="例如 cnc_machine"
              data-kb-devtype-input={prefix}
              className="h-9 w-full rounded-xl border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-3 font-mono text-xs text-[var(--text-primary)] placeholder:font-sans placeholder:text-[var(--text-muted)] focus:border-[var(--glass-border-strong)] focus:outline-none"
            />
          </label>
          <div className="flex flex-wrap gap-1.5">
            {deviceTypeOptions.map((preset) => (
              <button
                key={preset}
                type="button"
                onClick={() => onDevTypeChange(preset)}
                className={cn(
                  "rounded-full border px-2 py-0.5 font-mono text-[10.5px] transition-colors cursor-pointer",
                  devType === preset
                    ? "border-violet-500/35 bg-violet-500/14 text-violet-700 dark:text-violet-300"
                    : "border-[var(--glass-border)] bg-[var(--glass-pill-bg)] text-[var(--text-muted)] hover:text-[var(--text-primary)]",
                )}
              >
                {preset}
              </button>
            ))}
          </div>
        </div>
      )}

      {scopeType === "global" && (
        <p className="m-0 text-[11px] leading-relaxed text-[var(--text-muted)]">
          全厂通用规范：任意设备协同诊断时均可作为兜底参考命中，检索权重低于设备专属与产线/机型手册。
        </p>
      )}
    </div>
  );

  const previewMeta = previewDoc ?? previewSummary;

  return (
    <div data-knowledge-view="true" className="mx-auto max-w-5xl space-y-5">
      {/* Editorial Header + Main Actions */}
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <div className="text-[10.5px] font-medium uppercase tracking-[0.2em] text-[var(--text-muted)]">
            DYNAMIC SOP KNOWLEDGE BASE &amp; SCOPED RAG
          </div>
          <h2 className="mt-1 text-2xl font-semibold tracking-tight text-[var(--text-primary)]">
            SOP 维修手册知识库
          </h2>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {!canWrite && (
            <span
              data-kb-readonly-pill="true"
              className="inline-flex h-8 items-center gap-1.5 rounded-full border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] px-3 text-[11px] font-medium text-[var(--text-muted)]"
            >
              <Lock className="h-3 w-3" />
              <span>只读查阅模式</span>
            </span>
          )}

          <RippleButton
            variant="glass"
            size="sm"
            data-kb-search-open-btn="true"
            onClick={openSandboxModal}
          >
            <Search className="h-3.5 w-3.5" />
            <span>检索测试</span>
          </RippleButton>

          {canWrite && (
            <RippleButton
              variant="apple"
              size="sm"
              data-kb-upload-open-btn="true"
              onClick={() => openCreateModal()}
            >
              <Plus className="h-3.5 w-3.5" />
              <span>上传手册</span>
            </RippleButton>
          )}

          <button
            type="button"
            aria-label="刷新知识库手册"
            onClick={() => void loadAll(true)}
            disabled={refreshing}
            className="flex h-8 w-8 items-center justify-center rounded-full text-[var(--text-muted)] transition-colors hover:bg-[var(--glass-pill-bg)] hover:text-[var(--text-primary)] cursor-pointer disabled:opacity-40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400"
          >
            <RefreshCw className={cn("h-3.5 w-3.5", refreshing && "animate-spin")} />
          </button>
        </div>
      </div>

      {/* Compact Single-Line Knowledge Posture Summary Bar */}
      <AppleSurface
        as="section"
        data-kb-summary-bar="true"
        className="liquid-glass-elevated flex flex-wrap items-center justify-between gap-x-6 gap-y-3 rounded-2xl px-5 py-3.5"
      >
        <div className="flex flex-wrap items-center gap-x-5 gap-y-2 text-xs">
          <div className="flex items-baseline gap-1.5">
            <span className="text-[11px] text-[var(--text-muted)]">总手册</span>
            <span
              data-kb-stat-total="true"
              className="font-mono text-base font-semibold tabular-nums text-[var(--text-primary)]"
            >
              <NumberTicker value={summaryStats.total} />
            </span>
          </div>

          <span className="hidden h-3.5 w-px bg-[var(--glass-hairline)] sm:inline-block" />

          <div className="flex items-baseline gap-1.5">
            <span className="text-[11px] text-[var(--text-muted)]">自定义</span>
            <span
              data-kb-stat-custom="true"
              className="font-mono text-base font-semibold tabular-nums text-emerald-600 dark:text-emerald-400"
            >
              <NumberTicker value={summaryStats.customCount} />
            </span>
          </div>

          <span className="hidden h-3.5 w-px bg-[var(--glass-hairline)] sm:inline-block" />

          <div className="flex items-baseline gap-1.5">
            <span className="text-[11px] text-[var(--text-muted)]">预置 SOP</span>
            <span
              data-kb-stat-builtin="true"
              className="font-mono text-base font-semibold tabular-nums text-[var(--text-primary)]"
            >
              <NumberTicker value={summaryStats.builtinCount} />
            </span>
          </div>

          <span className="hidden h-3.5 w-px bg-[var(--glass-hairline)] sm:inline-block" />

          <div className="flex items-baseline gap-1.5">
            <span className="text-[11px] text-[var(--text-muted)]">活跃索引切片</span>
            <span
              data-kb-stat-chunks="true"
              className="font-mono text-base font-semibold tabular-nums text-[var(--text-primary)]"
            >
              <NumberTicker value={summaryStats.activeChunks} />
            </span>
          </div>
        </div>

        <div className="flex items-center gap-2">
          {knowledgeMcpEnabled ? (
            <span
              data-kb-mcp-badge="online"
              className="inline-flex items-center gap-1.5 whitespace-nowrap rounded-full border border-[var(--semantic-ok-border)] bg-[var(--semantic-ok-soft)] px-2.5 py-1 text-[11px] font-medium text-emerald-700 dark:text-emerald-300"
            >
              <span className="relative flex h-1.5 w-1.5">
                <span className="animate-pulse-ring absolute inline-flex h-full w-full rounded-full bg-emerald-400" />
                <span className="relative inline-flex h-1.5 w-1.5 rounded-full bg-emerald-500" />
              </span>
              <span className="font-mono">knowledge-mcp</span>
              <span>· 0s 热重载在线</span>
            </span>
          ) : (
            <button
              type="button"
              data-kb-mcp-badge="offline"
              onClick={onJumpToMcp}
              className="inline-flex items-center gap-1.5 whitespace-nowrap rounded-full border border-[var(--semantic-warn-border)] bg-[var(--semantic-warn-soft)] px-2.5 py-1 text-[11px] font-medium text-amber-700 dark:text-amber-300 transition-opacity hover:opacity-85 cursor-pointer"
            >
              <span className="h-1.5 w-1.5 rounded-full bg-amber-500" />
              <span className="font-mono">knowledge-mcp</span>
              <span>已停用 · 点击前往恢复</span>
            </button>
          )}
        </div>
      </AppleSurface>

      {/* Error Banner */}
      {errorMsg && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-[var(--semantic-danger-border)] bg-[var(--semantic-danger-soft)] px-4 py-3 text-xs text-rose-700 dark:text-rose-200">
          <div className="flex items-center gap-2">
            <AlertTriangle className="h-4 w-4 shrink-0" />
            <span>{errorMsg}</span>
          </div>
          <RippleButton variant="glass" size="xs" onClick={() => void loadAll(true)}>
            重试
          </RippleButton>
        </div>
      )}

      {/* Contextual Device Filter Banner (When jumped from AssetIngestView) */}
      {deviceFilterId && (
        <div
          data-kb-device-context-banner="true"
          className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-emerald-500/25 bg-emerald-500/8 px-4 py-3 text-xs"
        >
          <div className="flex flex-wrap items-center gap-2">
            <BookOpen className="h-3.5 w-3.5 text-emerald-600 dark:text-emerald-400" />
            <span className="text-[var(--text-secondary)]">
              当前已筛选设备专属手册：
            </span>
            <code className="rounded-md border border-emerald-500/30 bg-emerald-500/12 px-2 py-0.5 font-mono text-[11.5px] font-semibold text-emerald-700 dark:text-emerald-300">
              {deviceFilterId}
            </code>
            {filterDeviceObj && (
              <span className="text-[var(--text-muted)]">
                ({filterDeviceObj.name} · {filterDeviceObj.line_id})
              </span>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {canWrite && (
              <RippleButton
                variant="apple"
                size="xs"
                data-kb-upload-for-device-btn="true"
                onClick={() =>
                  openCreateModal({
                    scopeType: "device",
                    deviceId: deviceFilterId,
                  })
                }
              >
                <Plus className="h-3 w-3" />
                <span>为 {deviceFilterId} 上传专属手册</span>
              </RippleButton>
            )}
            <RippleButton
              variant="glass"
              size="xs"
              data-kb-clear-device-filter="true"
              onClick={() => {
                setDeviceFilterId(null);
                onClearInitialDevice?.();
              }}
            >
              <FilterX className="h-3 w-3" />
              <span>清除筛选</span>
            </RippleButton>
          </div>
        </div>
      )}

      {/* Segmented Scope Filter + Keyword Search */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div
          role="tablist"
          aria-label="知识库作用域筛选"
          className="inline-flex flex-wrap items-center gap-0.5 rounded-2xl sm:rounded-full bg-[var(--glass-pill-bg)] p-0.5"
        >
          {(
            [
              { id: "all", label: "全部" },
              { id: "device", label: "设备专属" },
              { id: "line_or_type", label: "产线 / 机型" },
              { id: "global_custom", label: "全厂通用" },
              { id: "builtin", label: "内置预置" },
            ] as const
          ).map((tab) => {
            const active = scopeFilter === tab.id;
            return (
              <button
                key={tab.id}
                type="button"
                role="tab"
                aria-selected={active}
                data-kb-filter-tab={tab.id}
                onClick={() => setScopeFilter(tab.id)}
                className={cn(
                  "relative rounded-full px-3 py-1 text-xs font-medium whitespace-nowrap transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400",
                  active
                    ? "text-[var(--text-primary)]"
                    : "text-[var(--text-muted)] hover:text-[var(--text-primary)]",
                )}
              >
                {active && (
                  <motion.span
                    layoutId="kb-scope-filter-pill"
                    transition={APPLE_SPRING}
                    aria-hidden="true"
                    className="liquid-pill-active pointer-events-none absolute inset-0 rounded-full"
                  />
                )}
                <span className="relative z-10">{tab.label}</span>
              </button>
            );
          })}
        </div>

        <div className="relative w-full sm:w-64">
          <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-[var(--text-muted)]" />
          <input
            type="text"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder="搜索标题、文件名、设备编号…"
            data-kb-search-input="true"
            className="h-8 w-full rounded-full border border-[var(--glass-border)] bg-[var(--glass-input-bg)] pl-8 pr-8 text-xs text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:border-[var(--glass-border-strong)] focus:outline-none"
          />
          {searchQuery && (
            <button
              type="button"
              aria-label="清空搜索关键词"
              onClick={() => setSearchQuery("")}
              className="absolute right-2.5 top-1/2 -translate-y-1/2 text-[var(--text-muted)] hover:text-[var(--text-primary)] cursor-pointer"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          )}
        </div>
      </div>

      {/* SOP Manual List */}
      <AppleSurface
        as="section"
        className="liquid-glass-elevated overflow-hidden rounded-2xl"
      >
        {loading && docs.length === 0 ? (
          <div className="space-y-2 p-4">
            {[0, 1, 2, 3, 4].map((i) => (
              <Skeleton key={i} className="h-[68px] rounded-xl" />
            ))}
          </div>
        ) : filteredDocs.length === 0 ? (
          <div className="flex flex-col items-center justify-center gap-2.5 py-14 px-6 text-center">
            <div className="flex h-10 w-10 items-center justify-center rounded-full border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] text-[var(--text-muted)]">
              <BookOpen className="h-4 w-4" />
            </div>
            <p className="m-0 text-xs font-medium text-[var(--text-primary)]">
              {deviceFilterId
                ? `设备 ${deviceFilterId} 暂未绑定专属维修手册`
                : "当前筛选条件下暂无 SOP 手册"}
            </p>
            <p className="m-0 max-w-sm text-[11.5px] text-[var(--text-muted)]">
              支持上传 PDF / DOCX / Markdown / TXT 手册或在线撰写，入库后 0 秒热重载至多智能体 RAG 索引。
            </p>
            {canWrite && (
              <div className="mt-1">
                <RippleButton
                  variant="glass"
                  size="xs"
                  onClick={() =>
                    openCreateModal(
                      deviceFilterId
                        ? { scopeType: "device", deviceId: deviceFilterId }
                        : undefined,
                    )
                  }
                >
                  <Plus className="h-3 w-3" />
                  <span>
                    {deviceFilterId
                      ? `为 ${deviceFilterId} 上传专属手册`
                      : "上传第一份自定义手册"}
                  </span>
                </RippleButton>
              </div>
            )}
          </div>
        ) : (
          <div key={scopeFilter} className="divide-y divide-[var(--glass-hairline)]">
            {filteredDocs.map((doc, idx) => {
              const fmt = getOwn(FORMAT_META, doc.file_format) ?? FORMAT_META.txt;
              const FmtIcon = fmt.icon;
              const scopeKey = doc.is_builtin ? "builtin" : doc.scope_type;
              const scopeClass =
                getOwn(SCOPE_STYLE, scopeKey) ?? SCOPE_STYLE.builtin;
              const isBusy = Boolean(getOwn(busyDocIds, doc.doc_id));

              return (
                <motion.div
                  key={doc.doc_id}
                  initial={prefersReduced ? false : { opacity: 0, y: 6 }}
                  animate={{ opacity: 1, y: 0 }}
                  transition={{
                    duration: 0.22,
                    delay: appleStaggerDelay(idx, 0.028),
                    ease: APPLE_EASE,
                  }}
                  data-kb-doc-row={doc.doc_id}
                  className={cn(
                    "flex flex-col gap-3 px-4 py-3.5 sm:flex-row sm:items-center sm:justify-between sm:px-5 transition-colors hover:bg-[var(--surface-subtle)]",
                    !doc.is_active && "opacity-65",
                  )}
                >
                  <div className="flex min-w-0 flex-1 items-start gap-3">
                    <div
                      className={cn(
                        "mt-0.5 flex h-9 w-9 shrink-0 flex-col items-center justify-center rounded-xl border text-[9px] font-mono font-semibold tracking-tight",
                        fmt.className,
                      )}
                    >
                      <FmtIcon className="h-3.5 w-3.5" />
                      <span className="mt-0.5 leading-none">{fmt.label}</span>
                    </div>

                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="truncate text-[13.5px] font-medium text-[var(--text-primary)]">
                          {doc.title}
                        </span>
                        <span
                          data-kb-scope-badge={doc.doc_id}
                          className={cn(
                            "inline-flex items-center rounded-full border px-2 py-0.5 text-[10px] font-medium leading-none whitespace-nowrap",
                            scopeClass,
                          )}
                        >
                          {doc.scope_label}
                        </span>
                        {!doc.is_active && (
                          <Badge variant="neutral">已停用</Badge>
                        )}
                      </div>

                      <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 font-mono text-[11px] tabular-nums text-[var(--text-muted)]">
                        <span className="max-w-[240px] truncate">{doc.filename}</span>
                        <span>·</span>
                        <span>
                          {doc.chunk_count} 切片 ·{" "}
                          {doc.char_count.toLocaleString("zh-CN")} 字
                        </span>
                        <span>·</span>
                        <span>{doc.uploaded_by}</span>
                        <span className="hidden sm:inline">·</span>
                        <span className="hidden sm:inline">
                          {formatDateTime(doc.updated_at)}
                        </span>
                      </div>

                      {doc.description && (
                        <p className="mt-1 mb-0 line-clamp-1 text-xs text-[var(--text-secondary)]">
                          {doc.description}
                        </p>
                      )}
                    </div>
                  </div>

                  {/* Right Actions */}
                  <div className="flex shrink-0 flex-wrap items-center justify-end gap-2">
                    <RippleButton
                      variant="glass"
                      size="xs"
                      data-kb-preview-btn={doc.doc_id}
                      onClick={() => void openPreviewModal(doc)}
                    >
                      <Layers className="h-3 w-3" />
                      <span>预览切片</span>
                    </RippleButton>

                    {doc.is_builtin ? (
                      <span
                        data-kb-builtin-lock={doc.doc_id}
                        className="inline-flex h-7 items-center gap-1 rounded-full border border-[var(--glass-hairline)] bg-[var(--glass-subtle-bg)] px-2.5 text-[10.5px] font-medium text-[var(--text-muted)] select-none"
                      >
                        <Lock className="h-2.5 w-2.5" />
                        <span>内置只读</span>
                      </span>
                    ) : (
                      <>
                        {canWrite && (
                          <>
                            <div className="flex items-center gap-1.5 pl-1">
                              <Switch
                                checked={doc.is_active}
                                disabled={isBusy}
                                aria-label={`切换手册 ${doc.title} 启用状态`}
                                data-kb-toggle-active={doc.doc_id}
                                onCheckedChange={(checked) =>
                                  void handleToggleActive(doc, checked)
                                }
                              />
                            </div>

                            <button
                              type="button"
                              disabled={isBusy}
                              aria-label={`编辑绑定 ${doc.title}`}
                              title="编辑标题与作用域绑定"
                              data-kb-edit-btn={doc.doc_id}
                              onClick={() => openEditModal(doc)}
                              className="flex h-7 w-7 items-center justify-center rounded-full border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] text-[var(--text-secondary)] transition-colors hover:border-[var(--glass-border-strong)] hover:text-[var(--text-primary)] cursor-pointer disabled:opacity-45"
                            >
                              <Pencil className="h-3 w-3" />
                            </button>
                          </>
                        )}

                        {canDelete && (
                          <button
                            type="button"
                            disabled={isBusy}
                            aria-label={`删除手册 ${doc.title}`}
                            title="删除此手册"
                            data-kb-delete-btn={doc.doc_id}
                            onClick={() => setDeleteTarget(doc)}
                            className="flex h-7 w-7 items-center justify-center rounded-full border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] text-[var(--text-muted)] transition-colors hover:border-[var(--semantic-danger-border)] hover:text-rose-500 cursor-pointer disabled:opacity-45"
                          >
                            <Trash2 className="h-3 w-3" />
                          </button>
                        )}
                      </>
                    )}
                  </div>
                </motion.div>
              );
            })}
          </div>
        )}
      </AppleSurface>

      {/* ================================================================
          DIALOG 1: Upload File / Create Text SOP Manual (Dual-Mode Tabs)
         ================================================================ */}
      <Dialog
        open={createOpen}
        onOpenChange={(open) => {
          if (!open && !submittingCreate) setCreateOpen(false);
        }}
      >
        <DialogContent className="max-h-[90vh] w-[min(92vw,580px)] max-w-[580px] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>上传 / 新建 SOP 维修手册</DialogTitle>
            <DialogDescription>
              自动解析 PDF / DOCX / Markdown / TXT 并结构化切片，保存后 0 秒热重载至 knowledge-mcp 索引。
            </DialogDescription>
          </DialogHeader>

          {/* Dual Mode Switcher */}
          <div className="mt-4 grid grid-cols-2 gap-1 rounded-2xl bg-[var(--glass-pill-bg)] p-1">
            <button
              type="button"
              disabled={submittingCreate}
              data-kb-create-tab="upload"
              onClick={() => {
                if (!submittingCreate) setCreateTab("upload");
              }}
              className={cn(
                "flex items-center justify-center gap-1.5 rounded-xl py-1.5 text-xs font-medium transition-colors cursor-pointer disabled:pointer-events-none disabled:opacity-50",
                createTab === "upload"
                  ? "liquid-pill-active text-[var(--text-primary)]"
                  : "text-[var(--text-muted)] hover:text-[var(--text-primary)]",
              )}
            >
              <Upload className="h-3.5 w-3.5" />
              <span>文件拖拽上传</span>
            </button>
            <button
              type="button"
              disabled={submittingCreate}
              data-kb-create-tab="text"
              onClick={() => {
                if (!submittingCreate) setCreateTab("text");
              }}
              className={cn(
                "flex items-center justify-center gap-1.5 rounded-xl py-1.5 text-xs font-medium transition-colors cursor-pointer disabled:pointer-events-none disabled:opacity-50",
                createTab === "text"
                  ? "liquid-pill-active text-[var(--text-primary)]"
                  : "text-[var(--text-muted)] hover:text-[var(--text-primary)]",
              )}
            >
              <FileCode2 className="h-3.5 w-3.5" />
              <span>在线粘贴 / 撰写</span>
            </button>
          </div>

          <div className="mt-4 space-y-4">
            {createTab === "upload" ? (
              <div className="space-y-3">
                <input
                  ref={fileInputRef}
                  type="file"
                  accept=".pdf,.docx,.md,.txt"
                  disabled={submittingCreate}
                  onChange={handleFileInputChange}
                  data-kb-file-input="true"
                  className="hidden"
                />
                <div
                  role="button"
                  tabIndex={submittingCreate ? -1 : 0}
                  aria-disabled={submittingCreate}
                  data-kb-dropzone="true"
                  onClick={() => {
                    if (!submittingCreate) fileInputRef.current?.click();
                  }}
                  onKeyDown={(e) => {
                    if (submittingCreate) return;
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      fileInputRef.current?.click();
                    }
                  }}
                  onDragOver={(e) => {
                    e.preventDefault();
                    if (!submittingCreate) setDraggingFile(true);
                  }}
                  onDragLeave={(e) => {
                    e.preventDefault();
                    setDraggingFile(false);
                  }}
                  onDrop={handleDropFile}
                  className={cn(
                    "flex flex-col items-center justify-center gap-2 rounded-2xl border border-dashed px-4 py-6 text-center transition-colors cursor-pointer",
                    submittingCreate && "pointer-events-none opacity-60",
                    draggingFile
                      ? "border-sky-400 bg-sky-500/8"
                      : "border-[var(--glass-border-strong)] bg-[var(--glass-subtle-bg)] hover:bg-[var(--surface-hover)]",
                  )}
                >
                  {selectedFile ? (
                    <div className="flex w-full items-center justify-between gap-3 px-2 text-left">
                      <div className="min-w-0">
                        <div className="truncate text-xs font-medium text-[var(--text-primary)]">
                          {selectedFile.name}
                        </div>
                        <div className="mt-0.5 font-mono text-[11px] text-[var(--text-muted)]">
                          {formatBytes(selectedFile.size)} · 格式校验通过
                        </div>
                      </div>
                      <button
                        type="button"
                        disabled={submittingCreate}
                        onClick={(e) => {
                          e.stopPropagation();
                          if (submittingCreate) return;
                          setSelectedFile(null);
                          setFileError(null);
                        }}
                        className="rounded-full border border-[var(--glass-border)] px-2.5 py-1 text-[11px] text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer disabled:pointer-events-none disabled:opacity-45"
                      >
                        重选
                      </button>
                    </div>
                  ) : (
                    <>
                      <div className="flex h-10 w-10 items-center justify-center rounded-full border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] text-[var(--text-secondary)]">
                        <Upload className="h-4 w-4" />
                      </div>
                      <div className="text-xs font-medium text-[var(--text-primary)]">
                        点击选择或拖拽维修手册至此
                      </div>
                      <div className="text-[11px] text-[var(--text-muted)]">
                        支持 <span className="font-mono">.pdf</span> /{" "}
                        <span className="font-mono">.docx</span> /{" "}
                        <span className="font-mono">.md</span> /{" "}
                        <span className="font-mono">.txt</span>，单文件不超过 10 MB
                      </div>
                    </>
                  )}
                </div>

                {fileError && (
                  <p className="m-0 text-xs text-rose-600 dark:text-rose-400">
                    {fileError}
                  </p>
                )}

                <label className="block space-y-1.5">
                  <span className="text-xs font-medium text-[var(--text-secondary)]">
                    手册标题（可选，留空自动使用文件名）
                  </span>
                  <input
                    type="text"
                    maxLength={200}
                    value={formTitle}
                    onChange={(e) => setFormTitle(e.target.value)}
                    placeholder="例如 CNC-01 主轴温控与伺服报警处置手册"
                    data-kb-title-input="upload"
                    className="h-9 w-full rounded-xl border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-3 text-xs text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:border-[var(--glass-border-strong)] focus:outline-none"
                  />
                </label>
              </div>
            ) : (
              <div className="space-y-3">
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                  <label className="block space-y-1.5 sm:col-span-2">
                    <span className="text-xs font-medium text-[var(--text-secondary)]">
                      手册标题 *
                    </span>
                    <input
                      type="text"
                      maxLength={200}
                      value={formTitle}
                      onChange={(e) => setFormTitle(e.target.value)}
                      placeholder="例如 cnc-01 专属故障码 ERR-DEMO-8848 排查规范"
                      data-kb-title-input="text"
                      className="h-9 w-full rounded-xl border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-3 text-xs text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:border-[var(--glass-border-strong)] focus:outline-none"
                    />
                  </label>

                  <label className="block space-y-1.5">
                    <span className="text-xs font-medium text-[var(--text-secondary)]">
                      文档格式
                    </span>
                    <select
                      value={textFormat}
                      onChange={(e) =>
                        setTextFormat(e.target.value === "txt" ? "txt" : "md")
                      }
                      data-kb-text-format-select="true"
                      className="h-9 w-full rounded-xl border border-[var(--glass-border)] bg-[var(--surface-input)] px-3 text-xs text-[var(--text-primary)] focus:border-[var(--glass-border-strong)] focus:outline-none"
                    >
                      <option value="md">Markdown (.md)</option>
                      <option value="txt">纯文本 (.txt)</option>
                    </select>
                  </label>
                </div>

                <label className="block space-y-1.5">
                  <span className="text-xs font-medium text-[var(--text-secondary)]">
                    手册正文内容 *（支持使用 ## 章节标题自动切分片段）
                  </span>
                  <textarea
                    rows={7}
                    maxLength={500000}
                    value={textContent}
                    onChange={(e) => setTextContent(e.target.value)}
                    placeholder={
                      "## 故障现象与触发条件\n当主轴报 ERR-DEMO-8848 时...\n\n## 标准排查与维修步骤\n1. 检查冷却油泵压力...\n2. 复位编码器并验证温升..."
                    }
                    data-kb-text-content="true"
                    className="w-full resize-y rounded-xl border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-3 py-2.5 font-mono text-xs leading-relaxed text-[var(--text-primary)] placeholder:font-sans placeholder:text-[var(--text-muted)] focus:border-[var(--glass-border-strong)] focus:outline-none"
                  />
                </label>
              </div>
            )}

            {renderScopeSelector(
              formScopeType,
              setFormScopeType,
              formDeviceId,
              setFormDeviceId,
              formLineId,
              setFormLineId,
              formDeviceType,
              setFormDeviceType,
              "create",
            )}

            <label className="block space-y-1.5">
              <span className="text-xs font-medium text-[var(--text-secondary)]">
                适用范围摘要（可选）
              </span>
              <input
                type="text"
                maxLength={1000}
                value={formDesc}
                onChange={(e) => setFormDesc(e.target.value)}
                placeholder="例如 适用于 2026 款主轴伺服单元过温与编码器故障处置"
                data-kb-desc-input="create"
                className="h-9 w-full rounded-xl border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-3 text-xs text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:border-[var(--glass-border-strong)] focus:outline-none"
              />
            </label>
          </div>

          <DialogFooter>
            <RippleButton
              variant="glass"
              size="sm"
              disabled={submittingCreate}
              onClick={() => setCreateOpen(false)}
            >
              取消
            </RippleButton>
            <RippleButton
              variant="apple"
              size="sm"
              disabled={submittingCreate}
              data-kb-create-submit="true"
              onClick={() => void handleCreateSubmit()}
            >
              {submittingCreate ? (
                <>
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  <span>正在解析切片…</span>
                </>
              ) : (
                <>
                  <Sparkles className="h-3.5 w-3.5" />
                  <span>切片入库并热重载</span>
                </>
              )}
            </RippleButton>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* ================================================================
          DIALOG 2: Preview Parsed Chunks Drawer / Modal
         ================================================================ */}
      <Dialog
        open={previewOpen}
        onOpenChange={(open) => {
          if (!open) closePreviewModal();
        }}
      >
        <DialogContent
          data-kb-preview-dialog="true"
          className="max-h-[88vh] w-[min(92vw,680px)] max-w-[680px] overflow-hidden"
        >
          <div className="flex max-h-[calc(88vh-3rem)] flex-col overflow-hidden">
            <DialogHeader className="shrink-0">
              <DialogTitle className="flex flex-wrap items-center gap-2">
                <span className="truncate">{previewMeta?.title ?? "手册切片详情"}</span>
                {previewMeta && (
                  <span
                    className={cn(
                      "inline-flex items-center rounded-full border px-2 py-0.5 text-[10px] font-medium leading-none",
                      getOwn(
                        SCOPE_STYLE,
                        previewMeta.is_builtin ? "builtin" : previewMeta.scope_type,
                      ) ?? SCOPE_STYLE.builtin,
                    )}
                  >
                    {previewMeta.scope_label}
                  </span>
                )}
              </DialogTitle>
              {previewMeta && (
                <DialogDescription className="font-mono text-[11px] tabular-nums">
                  {previewMeta.filename} · {previewMeta.chunk_count} 个索引切片 ·{" "}
                  {previewMeta.char_count.toLocaleString("zh-CN")} 字 · 上传者{" "}
                  {previewMeta.uploaded_by}
                </DialogDescription>
              )}
            </DialogHeader>

            <div
              data-kb-preview-scroll="true"
              className="mt-4 min-h-0 flex-1 space-y-3 overflow-y-auto pr-1"
            >
              {previewMeta?.description && (
                <div className="rounded-xl border border-[var(--glass-hairline)] bg-[var(--glass-subtle-bg)] px-3.5 py-2.5 text-xs text-[var(--text-secondary)]">
                  {previewMeta.description}
                </div>
              )}

              {previewLoading ? (
                <div className="space-y-2.5">
                  {[0, 1, 2].map((i) => (
                    <Skeleton key={i} className="h-28 rounded-2xl" />
                  ))}
                </div>
              ) : previewError ? (
                <div className="rounded-xl border border-[var(--semantic-danger-border)] bg-[var(--semantic-danger-soft)] px-4 py-3 text-xs text-rose-700 dark:text-rose-200">
                  {previewError}
                </div>
              ) : previewDoc && previewDoc.chunks.length > 0 ? (
                <div className="space-y-3">
                  {previewDoc.chunks.map((chunk) => (
                    <article
                      key={chunk.chunk_id}
                      data-kb-chunk-card={chunk.chunk_id}
                      className="rounded-2xl border border-[var(--glass-hairline)] bg-[var(--glass-subtle-bg)] p-4 space-y-2"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--glass-hairline)] pb-2">
                        <div className="flex min-w-0 items-center gap-2">
                          <span className="rounded-md border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] px-1.5 py-0.5 font-mono text-[10.5px] font-medium tabular-nums text-[var(--text-muted)]">
                            #{String(chunk.chunk_index + 1).padStart(2, "0")}
                          </span>
                          <h4 className="m-0 truncate text-xs font-semibold text-[var(--text-primary)]">
                            {chunk.section_title}
                          </h4>
                        </div>
                        <span className="shrink-0 font-mono text-[10.5px] tabular-nums text-[var(--text-muted)]">
                          {chunk.char_count} 字
                        </span>
                      </div>

                      <div className="kb-markdown break-words text-xs leading-relaxed text-[var(--text-secondary)]">
                        <ReactMarkdown
                          remarkPlugins={[remarkGfm]}
                          components={{
                            h1: ({ children }) => <h1 className="my-2 text-base font-semibold text-[var(--text-primary)]">{children}</h1>,
                            h2: ({ children }) => <h2 className="my-2 text-sm font-semibold text-[var(--text-primary)]">{children}</h2>,
                            h3: ({ children }) => <h3 className="my-2 text-xs font-semibold text-[var(--text-primary)]">{children}</h3>,
                            p: ({ children }) => <p className="my-2 whitespace-pre-wrap">{children}</p>,
                            ul: ({ children }) => <ul className="my-2 list-disc space-y-1 pl-5">{children}</ul>,
                            ol: ({ children }) => <ol className="my-2 list-decimal space-y-1 pl-5">{children}</ol>,
                            li: ({ children }) => <li>{children}</li>,
                            blockquote: ({ children }) => <blockquote className="my-2 border-l-2 border-[var(--glass-border-strong)] pl-3 opacity-80">{children}</blockquote>,
                            code: ({ children, className }) => className
                              ? <code className="font-mono text-[11px]">{children}</code>
                              : <code className="rounded bg-[var(--glass-pill-bg)] px-1 font-mono text-[11px]">{children}</code>,
                            pre: ({ children }) => <pre className="my-2 overflow-x-auto rounded-lg bg-[var(--glass-code-bg)] p-3 font-mono text-[11px]">{children}</pre>,
                            table: ({ children }) => <div className="my-2 overflow-x-auto"><table className="w-full border-collapse text-left">{children}</table></div>,
                            th: ({ children }) => <th className="border border-[var(--glass-hairline)] px-2 py-1 font-semibold">{children}</th>,
                            td: ({ children }) => <td className="border border-[var(--glass-hairline)] px-2 py-1">{children}</td>,
                            a: ({ children, href }) => <a href={href} target="_blank" rel="noreferrer" className="underline underline-offset-2">{children}</a>,
                          }}
                        >
                          {chunk.content}
                        </ReactMarkdown>
                      </div>

                      {chunk.keywords.length > 0 && (
                        <div className="flex flex-wrap gap-1 pt-1">
                          {chunk.keywords.slice(0, 8).map((kw) => (
                            <span
                              key={kw}
                              className="rounded-md bg-[var(--glass-pill-bg)] px-1.5 py-0.5 font-mono text-[10px] text-[var(--text-muted)]"
                            >
                              {kw}
                            </span>
                          ))}
                        </div>
                      )}
                    </article>
                  ))}
                </div>
              ) : (
                <div className="py-10 text-center text-xs text-[var(--text-muted)]">
                  暂无可展示的切片内容。
                </div>
              )}
            </div>

            <DialogFooter className="shrink-0">
              <RippleButton
                variant="glass"
                size="sm"
                data-kb-preview-close="true"
                onClick={closePreviewModal}
              >
                关闭
              </RippleButton>
            </DialogFooter>
          </div>
        </DialogContent>
      </Dialog>

      {/* ================================================================
          DIALOG 3: Edit Scope Binding & Metadata
         ================================================================ */}
      <Dialog
        open={editTarget !== null}
        onOpenChange={(open) => {
          if (!open && !savingEdit) setEditTarget(null);
        }}
      >
        <DialogContent className="max-h-[88vh] max-w-[540px] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>编辑手册与作用域绑定</DialogTitle>
            <DialogDescription>
              修改绑定设备/产线/机型后，系统将立即热重载 knowledge-mcp 检索索引。
            </DialogDescription>
          </DialogHeader>

          <div className="mt-4 space-y-4">
            <label className="block space-y-1.5">
              <span className="text-xs font-medium text-[var(--text-secondary)]">
                手册标题 *
              </span>
              <input
                type="text"
                maxLength={200}
                value={editTitle}
                onChange={(e) => setEditTitle(e.target.value)}
                data-kb-edit-title="true"
                className="h-9 w-full rounded-xl border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-3 text-xs text-[var(--text-primary)] focus:border-[var(--glass-border-strong)] focus:outline-none"
              />
            </label>

            {renderScopeSelector(
              editScopeType,
              setEditScopeType,
              editDeviceId,
              setEditDeviceId,
              editLineId,
              setEditLineId,
              editDeviceType,
              setEditDeviceType,
              "edit",
            )}

            <label className="block space-y-1.5">
              <span className="text-xs font-medium text-[var(--text-secondary)]">
                摘要说明（可选）
              </span>
              <input
                type="text"
                maxLength={1000}
                value={editDesc}
                onChange={(e) => setEditDesc(e.target.value)}
                className="h-9 w-full rounded-xl border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-3 text-xs text-[var(--text-primary)] focus:border-[var(--glass-border-strong)] focus:outline-none"
              />
            </label>

            <div className="flex items-center justify-between rounded-xl border border-[var(--glass-hairline)] bg-[var(--glass-subtle-bg)] px-3.5 py-2.5">
              <div>
                <div className="text-xs font-medium text-[var(--text-primary)]">
                  参与多智能体实时检索
                </div>
                <div className="text-[11px] text-[var(--text-muted)]">
                  关闭后保留历史文档，但不进入 RAG 检索候选集
                </div>
              </div>
              <Switch
                checked={editActive}
                onCheckedChange={setEditActive}
                aria-label="是否启用本手册"
              />
            </div>
          </div>

          <DialogFooter>
            <RippleButton
              variant="glass"
              size="sm"
              disabled={savingEdit}
              onClick={() => setEditTarget(null)}
            >
              取消
            </RippleButton>
            <RippleButton
              variant="apple"
              size="sm"
              disabled={savingEdit}
              data-kb-edit-submit="true"
              onClick={() => void handleSaveEdit()}
            >
              {savingEdit ? (
                <>
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  <span>保存中…</span>
                </>
              ) : (
                <span>保存并热重载</span>
              )}
            </RippleButton>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* ================================================================
          DIALOG 4: Delete Confirmation (Admin Only)
         ================================================================ */}
      <Dialog
        open={deleteTarget !== null}
        onOpenChange={(open) => {
          if (!open && !deletingDoc) setDeleteTarget(null);
        }}
      >
        <DialogContent className="max-w-[440px]">
          <DialogHeader>
            <DialogTitle>确认删除 SOP 维修手册？</DialogTitle>
            <DialogDescription>
              删除后将级联清理全部 {deleteTarget?.chunk_count ?? 0} 个索引切片并立即热重载
              knowledge-mcp，此操作不可撤销。
            </DialogDescription>
          </DialogHeader>

          {deleteTarget && (
            <div className="mt-3 rounded-xl border border-[var(--glass-hairline)] bg-[var(--glass-subtle-bg)] px-3.5 py-2.5 text-xs">
              <div className="font-medium text-[var(--text-primary)]">
                {deleteTarget.title}
              </div>
              <div className="mt-0.5 font-mono text-[11px] text-[var(--text-muted)]">
                {deleteTarget.doc_id} · {deleteTarget.scope_label}
              </div>
            </div>
          )}

          <DialogFooter>
            <RippleButton
              variant="glass"
              size="sm"
              disabled={deletingDoc}
              onClick={() => setDeleteTarget(null)}
            >
              取消
            </RippleButton>
            <RippleButton
              variant="danger"
              size="sm"
              disabled={deletingDoc}
              data-kb-delete-confirm="true"
              onClick={() => void handleConfirmDelete()}
            >
              {deletingDoc ? (
                <>
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  <span>删除中…</span>
                </>
              ) : (
                <span>确认删除</span>
              )}
            </RippleButton>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* ================================================================
          DIALOG 5: Live Scoped Retrieval Sandbox (POST /api/knowledge/search)
         ================================================================ */}
      <Dialog
        open={sandboxOpen}
        onOpenChange={(open) => {
          if (!open) closeSandboxModal();
        }}
      >
        <DialogContent
          data-kb-sandbox-dialog="true"
          className="max-h-[88vh] w-[min(92vw,680px)] max-w-[680px] overflow-hidden"
        >
          <div className="flex max-h-[calc(88vh-3rem)] flex-col overflow-hidden">
            <DialogHeader className="shrink-0">
              <DialogTitle>实时作用域检索沙盒</DialogTitle>
              <DialogDescription>
                直连 knowledge-mcp 三级作用域检索，实时验证「设备专属优先命中、跨设备零串台」。
              </DialogDescription>
            </DialogHeader>

            <form
              onSubmit={(e) => void handleRunSandboxSearch(e)}
              className="mt-4 shrink-0 space-y-3"
            >
              <div className="flex flex-col gap-2 sm:flex-row">
                <input
                  type="text"
                  maxLength={500}
                  value={sandboxQuery}
                  onChange={(e) => setSandboxQuery(e.target.value)}
                  placeholder="输入故障码或现象，例如：主轴过温 ERR-DEMO-8848"
                  data-kb-sandbox-query="true"
                  className="h-9 flex-1 rounded-xl border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-3 text-xs text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:border-[var(--glass-border-strong)] focus:outline-none"
                />
                <RippleButton
                  type="submit"
                  variant="apple"
                  size="sm"
                  disabled={sandboxLoading}
                  data-kb-sandbox-submit="true"
                  className="shrink-0"
                >
                  {sandboxLoading ? (
                    <>
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      <span>检索中…</span>
                    </>
                  ) : (
                    <>
                      <Search className="h-3.5 w-3.5" />
                      <span>测试检索</span>
                    </>
                  )}
                </RippleButton>
              </div>

              <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
                <label className="block space-y-1 sm:col-span-2">
                  <span className="text-[11px] text-[var(--text-muted)]">
                    检索上下文设备（自动带入所属产线与机型）
                  </span>
                  <select
                    value={sandboxDeviceId}
                    onChange={(e) => setSandboxDeviceId(e.target.value)}
                    data-kb-sandbox-device="true"
                    className="h-8 w-full rounded-xl border border-[var(--glass-border)] bg-[var(--surface-input)] px-2.5 font-mono text-xs text-[var(--text-primary)] focus:border-[var(--glass-border-strong)] focus:outline-none"
                  >
                    <option value="">全厂通用视角（仅检索全局与预置手册）</option>
                    {devices.map((d) => (
                      <option key={d.device_id} value={d.device_id}>
                        {d.device_id} — {d.name} ({d.line_id} / {d.device_type})
                      </option>
                    ))}
                  </select>
                </label>

                <label className="block space-y-1">
                  <span className="text-[11px] text-[var(--text-muted)]">
                    返回上限 (Top-K)
                  </span>
                  <select
                    value={String(sandboxTopK)}
                    onChange={(e) => setSandboxTopK(Number(e.target.value))}
                    data-kb-sandbox-topk="true"
                    className="h-8 w-full rounded-xl border border-[var(--glass-border)] bg-[var(--surface-input)] px-2.5 font-mono text-xs text-[var(--text-primary)] focus:border-[var(--glass-border-strong)] focus:outline-none"
                  >
                    <option value="3">Top 3</option>
                    <option value="5">Top 5</option>
                    <option value="8">Top 8</option>
                  </select>
                </label>
              </div>
            </form>

            {/* Sandbox Results */}
            <div
              data-kb-sandbox-scroll="true"
              className="mt-4 min-h-0 flex-1 space-y-3 overflow-y-auto pr-1"
            >
              {sandboxError && (
                <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-[var(--semantic-danger-border)] bg-[var(--semantic-danger-soft)] px-3.5 py-2.5 text-xs text-rose-700 dark:text-rose-200">
                  <span>
                    {sandboxError.code ? `[${sandboxError.code}] ` : ""}
                    {sandboxError.message}
                  </span>
                  {sandboxError.code === "MCP_SERVER_DISABLED" && onJumpToMcp && (
                    <RippleButton
                      variant="apple"
                      size="xs"
                      onClick={() => {
                        closeSandboxModal();
                        onJumpToMcp();
                      }}
                    >
                      前往 MCP 启用
                    </RippleButton>
                  )}
                </div>
              )}

              {sandboxLoading ? (
                <div className="space-y-2.5">
                  {[0, 1, 2].map((i) => (
                    <Skeleton key={i} className="h-24 rounded-2xl" />
                  ))}
                </div>
              ) : sandboxResult ? (
                <>
                  <div
                    data-kb-sandbox-summary="true"
                    className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--glass-hairline)] pb-2 text-[11px] text-[var(--text-muted)]"
                  >
                    <span>
                      检索词：<strong className="text-[var(--text-primary)]">{sandboxResult.query}</strong>
                      {" · "}上下文：
                      <code
                        data-kb-sandbox-result-context="true"
                        className="font-mono text-[var(--text-primary)]"
                      >
                        {sandboxResultDeviceId || "global"}
                      </code>
                    </span>
                    <span className="font-mono tabular-nums">
                      命中 {sandboxResult.total} 条
                    </span>
                  </div>

                  {sandboxResult.results.length === 0 ? (
                    <div
                      data-kb-sandbox-empty="true"
                      className="rounded-2xl border border-dashed border-[var(--glass-border)] px-4 py-8 text-center text-xs text-[var(--text-muted)]"
                    >
                      当前设备作用域下未命中相关手册切片（其他设备的专属手册已被严格隔离，零串台）。
                    </div>
                  ) : (
                    <div className="space-y-2.5">
                      {sandboxResult.results.map((item, idx) => {
                        const pct = Math.min(
                          100,
                          Math.max(0, Math.round(item.score * 100)),
                        );
                        const scopeKey = item.is_builtin
                          ? "builtin"
                          : (item.scope_type ?? "global");
                        const scopeClass =
                          getOwn(SCOPE_STYLE, scopeKey) ?? SCOPE_STYLE.builtin;

                        return (
                          <div
                            key={`${item.doc_id ?? item.doc_name}-${idx}`}
                            data-kb-sandbox-hit={idx}
                            className="rounded-2xl border border-[var(--glass-hairline)] bg-[var(--glass-subtle-bg)] p-3.5 space-y-2"
                          >
                            <div className="flex items-start justify-between gap-3">
                              <div className="flex min-w-0 flex-1 flex-wrap items-center gap-x-2 gap-y-1">
                                <span className="rounded-md border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] px-1.5 py-0.5 font-mono text-[10.5px] font-semibold tabular-nums text-[var(--text-primary)]">
                                  #{idx + 1}
                                </span>
                                <span className="text-xs font-semibold text-[var(--text-primary)]">
                                  {item.doc_name}
                                </span>
                                <span className="text-[11px] text-[var(--text-muted)]">
                                  — {item.section}
                                </span>
                                {item.scope_label && (
                                  <span
                                    data-kb-sandbox-scope-badge={idx}
                                    className={cn(
                                      "inline-flex items-center rounded-full border px-2 py-0.5 text-[10px] font-medium leading-none whitespace-nowrap",
                                      scopeClass,
                                    )}
                                  >
                                    {item.scope_label}
                                  </span>
                                )}
                              </div>

                              <span className="shrink-0 pt-0.5 font-mono text-xs font-semibold tabular-nums text-emerald-600 dark:text-emerald-400">
                                {pct}%
                              </span>
                            </div>

                            <p className="m-0 whitespace-pre-wrap break-words text-xs leading-relaxed text-[var(--text-secondary)]">
                              {item.excerpt}
                            </p>
                          </div>
                        );
                      })}
                    </div>
                  )}
                </>
              ) : (
                <div className="rounded-2xl border border-dashed border-[var(--glass-border)] px-4 py-8 text-center text-xs text-[var(--text-muted)]">
                  输入故障码或设备症状并选择上下文设备，实时查看多智能体将引用的 Top-K SOP 切片。
                </div>
              )}
            </div>

            <DialogFooter className="shrink-0">
              <RippleButton
                variant="glass"
                size="sm"
                data-kb-sandbox-close="true"
                onClick={closeSandboxModal}
              >
                关闭
              </RippleButton>
            </DialogFooter>
          </div>
        </DialogContent>
      </Dialog>
    </div>
  );
}
