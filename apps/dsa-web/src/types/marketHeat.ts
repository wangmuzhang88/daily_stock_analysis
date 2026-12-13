export type MarketHeatStatus = 'ok' | 'unavailable';

export type MarketHeatAdvice = {
  date?: string | null;
  operationAdvice?: string | null;
  score?: number | null;
  summary?: string | null;
};

export type MarketHeatItem = {
  rank?: number | null;
  code: string;
  name: string;
  changePct?: number | null;
  held: boolean;
  heldQuantity?: number | null;
  latestAdvice?: MarketHeatAdvice | null;
};

export type MarketHeatSnapshot = {
  status: MarketHeatStatus;
  asOf: string;
  source?: string | null;
  items: MarketHeatItem[];
  warnings: string[];
};
