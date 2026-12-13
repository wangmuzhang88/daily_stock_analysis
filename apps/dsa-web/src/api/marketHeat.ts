import type {
  MarketHeatAdvice,
  MarketHeatItem,
  MarketHeatSnapshot,
} from '../types/marketHeat';
import apiClient from './index';

type RawAdvice = {
  date?: string | null;
  operation_advice?: string | null;
  score?: number | null;
  summary?: string | null;
};

type RawItem = {
  rank?: number | null;
  code?: string | null;
  name?: string | null;
  change_pct?: number | null;
  held?: boolean | null;
  held_quantity?: number | null;
  latest_advice?: RawAdvice | null;
};

type RawSnapshot = {
  status?: string | null;
  as_of?: string | null;
  source?: string | null;
  items?: RawItem[];
  warnings?: string[];
};

const normalizeText = (value: unknown): string | null => {
  if (value == null) return null;
  const text = String(value).trim();
  return text ? text : null;
};

const normalizeNumber = (value: unknown): number | null => {
  if (value == null || value === '') return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
};

function mapAdvice(raw: RawAdvice | null | undefined): MarketHeatAdvice | null {
  if (!raw) return null;
  return {
    date: normalizeText(raw.date),
    operationAdvice: normalizeText(raw.operation_advice),
    score: normalizeNumber(raw.score),
    summary: normalizeText(raw.summary),
  };
}

function mapItem(raw: RawItem): MarketHeatItem {
  return {
    rank: normalizeNumber(raw.rank),
    code: normalizeText(raw.code) ?? '',
    name: normalizeText(raw.name) ?? '',
    changePct: normalizeNumber(raw.change_pct),
    held: Boolean(raw.held),
    heldQuantity: normalizeNumber(raw.held_quantity),
    latestAdvice: mapAdvice(raw.latest_advice),
  };
}

export const marketHeatApi = {
  async getSnapshot(limit = 20): Promise<MarketHeatSnapshot> {
    const response = await apiClient.get<RawSnapshot>('/api/v1/market/heat', { params: { limit } });
    const data = response.data;
    return {
      status: data.status === 'ok' ? 'ok' : 'unavailable',
      asOf: normalizeText(data.as_of) ?? '',
      source: normalizeText(data.source),
      items: Array.isArray(data.items) ? data.items.map(mapItem) : [],
      warnings: Array.isArray(data.warnings) ? data.warnings.map(String) : [],
    };
  },
};
