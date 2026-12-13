import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import MarketHeatPage from '../MarketHeatPage';

const { getSnapshot } = vi.hoisted(() => ({ getSnapshot: vi.fn() }));

vi.mock('../../api/marketHeat', () => ({
  marketHeatApi: { getSnapshot: () => getSnapshot() },
}));

const snapshot = {
  status: 'ok',
  asOf: '2026-12-04T09:15:00',
  source: '东方财富人气榜',
  items: [
    {
      rank: 1,
      code: '600519',
      name: '贵州茅台',
      changePct: 1.23,
      held: true,
      heldQuantity: 1000,
      latestAdvice: {
        date: '2026-12-03',
        operationAdvice: '观望',
        score: 66,
        summary: '缩量整理，等待方向选择',
      },
    },
    {
      rank: 2,
      code: '000001',
      name: '平安银行',
      changePct: -0.45,
      held: false,
      heldQuantity: null,
      latestAdvice: null,
    },
  ],
  warnings: ['板块归属需要个股 → 板块映射，本期未接入，仅提供热榜与持仓交叉'],
};

beforeEach(() => {
  vi.clearAllMocks();
  getSnapshot.mockResolvedValue(snapshot);
});

describe('MarketHeatPage', () => {
  it('renders ranking rows with holdings and latest advice', async () => {
    render(<MemoryRouter><MarketHeatPage /></MemoryRouter>);

    expect(await screen.findByRole('heading', { name: '市场热度' })).toBeInTheDocument();
    expect(getSnapshot).toHaveBeenCalledTimes(1);
    expect(screen.getByText('东方财富人气榜')).toBeInTheDocument();

    const heldRow = screen.getByText('600519').closest('tr');
    expect(heldRow).toHaveTextContent('贵州茅台');
    expect(heldRow).toHaveTextContent('+1.23%');
    expect(heldRow).toHaveTextContent('1,000 股');
    expect(heldRow).toHaveTextContent('观望');
    expect(heldRow).toHaveTextContent('2026-12-03');

    const plainRow = screen.getByText('000001').closest('tr');
    expect(plainRow).toHaveTextContent('未持有');
    expect(plainRow).toHaveTextContent('-0.45%');
    expect(plainRow).toHaveTextContent('暂无建议');

    expect(screen.getByText(/板块归属需要个股/)).toBeInTheDocument();
    expect(screen.getByTitle('缩量整理，等待方向选择')).toBeInTheDocument();
  });

  it('renders the empty state when the snapshot is unavailable', async () => {
    getSnapshot.mockResolvedValue({
      status: 'unavailable',
      asOf: '2026-12-04T09:15:00',
      source: null,
      items: [],
      warnings: [],
    });

    render(<MemoryRouter><MarketHeatPage /></MemoryRouter>);

    expect(await screen.findByText('人气榜数据暂不可用，稍后重试')).toBeInTheDocument();
    expect(screen.getByText('来源未标注')).toBeInTheDocument();
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
    expect(screen.queryByText('暂无建议')).not.toBeInTheDocument();
  });
});
