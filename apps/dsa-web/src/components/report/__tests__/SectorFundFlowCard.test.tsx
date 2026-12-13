import type React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { SectorFundFlowCard } from '../SectorFundFlowCard';
import { rollingSumValues } from '../../../utils/sectorFundFlow';

vi.mock('recharts', () => ({
  ResponsiveContainer: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
  LineChart: ({ children }: { children: React.ReactNode }) => <div data-testid="line-chart">{children}</div>,
  Line: ({ dataKey, unit }: { dataKey: string; unit?: string }) => (
    <span data-testid={`line-${dataKey}`}>{`${dataKey}${unit ?? ''}`}</span>
  ),
  CartesianGrid: () => null,
  XAxis: () => null,
  YAxis: () => null,
  Tooltip: () => null,
  ReferenceLine: () => null,
}));

const payload = {
  sector_fund_flow: {
    schema_version: 'sector-fund-flow-v1',
    status: 'ok',
    trade_date: '2026-11-27',
    unit: '亿元',
    board_count: 596,
    times: ['09:31', '09:32'],
    series: [
      { code: 'BK0447', name: '通信技术', net_inflow: 426.93, values: [1.2, 426.93] },
      { code: 'BK0617', name: '华为概念', net_inflow: 417.1, values: [0.8, 417.1] },
    ],
    ranking: {
      top: [
        { code: 'BK0447', name: '通信技术', net_inflow: 426.93 },
        { code: 'BK0617', name: '华为概念', net_inflow: 417.1 },
      ],
      bottom: [{ code: 'BK0475', name: '银行Ⅱ', net_inflow: -35.51 }],
    },
    source: '东方财富',
    warnings: [],
  },
};

const payloadWithDaily = {
  sector_fund_flow: {
    ...payload.sector_fund_flow,
    daily: {
      unit: '亿元',
      dates: ['2026-09-01', '2026-09-02'],
      series: [
        {
          code: 'BK0447',
          name: '通信技术',
          values: [10.5, 20.25],
          top_stocks: [
            { code: '600941', name: '中国移动', change_pct: 1.23, net_inflow: 5.5 },
            { code: '000063', name: '中兴通讯', change_pct: -0.5, net_inflow: -2.1 },
          ],
        },
        { code: 'BK0617', name: '华为概念', values: [1.0, null] },
      ],
    },
  },
};

const payloadRankingOnly = {
  sector_fund_flow: {
    schema_version: 'sector-fund-flow-v1',
    status: 'fallback',
    mode: 'ranking',
    trade_date: '2026-12-01',
    unit: '亿元',
    board_count: 477,
    ranking: {
      top: [{ code: 'THS:半导体', name: '半导体', net_inflow: 50.0 }],
      bottom: [{ code: 'THS:白酒', name: '白酒', net_inflow: -20.0 }],
    },
    cumulative: {
      d5: { top: [{ code: 'THS:元件', name: '元件', net_inflow: -83.5 }] },
      d20: { top: [{ code: 'THS:光刻机', name: '光刻机', net_inflow: 14.5 }] },
    },
    source: '同花顺',
    warnings: ['东方财富板块资金接口不可用，已降级为同花顺板块资金排行'],
  },
};

describe('SectorFundFlowCard', () => {
  it('renders chart, legend and rankings from snake_case payload', () => {
    render(<SectorFundFlowCard payload={payload} language="zh" />);

    expect(screen.getByTestId('sector-fund-flow-card')).toBeInTheDocument();
    expect(screen.getByText('板块资金动向')).toBeInTheDocument();
    expect(screen.getByText('2026-11-27')).toBeInTheDocument();
    expect(screen.getByText(/覆盖板块 596/)).toBeInTheDocument();
    expect(screen.getByTestId('line-通信技术')).toBeInTheDocument();
    expect(screen.getByTestId('line-华为概念')).toBeInTheDocument();
    expect(screen.getByText('净流入居前')).toBeInTheDocument();
    expect(screen.getByText('净流出居前')).toBeInTheDocument();
    expect(screen.getAllByText('+426.93').length).toBeGreaterThan(0);
    expect(screen.getByText('-35.51')).toBeInTheDocument();
  });

  it('toggles a series off when its legend item is clicked', () => {
    render(<SectorFundFlowCard payload={payload} language="zh" />);

    fireEvent.click(screen.getByRole('button', { name: /通信技术/ }));

    expect(screen.queryByTestId('line-通信技术')).not.toBeInTheDocument();
    expect(screen.getByTestId('line-华为概念')).toBeInTheDocument();
  });

  it('renders localized copy for en and ko', () => {
    const { unmount } = render(<SectorFundFlowCard payload={payload} language="en" />);
    expect(screen.getByText('Sector Fund Flow')).toBeInTheDocument();
    unmount();

    render(<SectorFundFlowCard payload={payload} language="ko" />);
    expect(screen.getByText('섹터 자금 동향')).toBeInTheDocument();
  });

  it('renders ranking-only fallback payload without intraday curve', () => {
    render(<SectorFundFlowCard payload={payloadRankingOnly} language="zh" />);

    expect(screen.getByTestId('sector-fund-flow-card')).toBeInTheDocument();
    expect(screen.getByText(/降级源/)).toBeInTheDocument();
    expect(screen.queryByTestId('line-chart')).not.toBeInTheDocument();
    expect(screen.getByText('净流入居前')).toBeInTheDocument();
    expect(screen.getByText('净流出居前')).toBeInTheDocument();
    expect(screen.getByText('5日累计净流入居前')).toBeInTheDocument();
    expect(screen.getByText('20日累计净流入居前')).toBeInTheDocument();
    expect(screen.getByText('半导体')).toBeInTheDocument();
    expect(screen.getByText('元件')).toBeInTheDocument();
    expect(screen.getByText('光刻机')).toBeInTheDocument();
    expect(screen.getAllByText(/同花顺/).length).toBeGreaterThan(0);
  });

  it('returns null without usable data', () => {
    const { container: empty } = render(<SectorFundFlowCard payload={null} />);
    expect(empty).toBeEmptyDOMElement();

    const { container: noUsable } = render(
      <SectorFundFlowCard
        payload={{
          sector_fund_flow: {
            ...payload.sector_fund_flow,
            times: [],
            series: [],
            ranking: { top: [], bottom: [] },
          },
        }}
      />,
    );
    expect(noUsable).toBeEmptyDOMElement();
  });

  it('drops mismatched series but keeps the ranking block', () => {
    render(
      <SectorFundFlowCard
        payload={{
          sector_fund_flow: {
            ...payload.sector_fund_flow,
            series: [{ code: 'BK0447', name: '通信技术', values: [1.2] }],
          },
        }}
      />,
    );

    expect(screen.queryByTestId('line-通信技术')).not.toBeInTheDocument();
    expect(screen.getByText('净流入居前')).toBeInTheDocument();
  });

  it('does not render tabs when daily data is absent', () => {
    render(<SectorFundFlowCard payload={payload} language="zh" />);

    expect(screen.queryByRole('tab')).not.toBeInTheDocument();
  });

  it('switches to the daily tab and hides the intraday ranking', () => {
    render(<SectorFundFlowCard payload={payloadWithDaily} language="zh" />);

    expect(screen.getByRole('tab', { name: '当日资金流' })).toBeInTheDocument();

    fireEvent.click(screen.getByRole('tab', { name: '日线净流入' }));

    expect(screen.getByRole('tab', { name: '日线净流入' })).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByText(/近 60 个交易日主力净流入/)).toBeInTheDocument();
    expect(screen.getByText('板块个股 Top10')).toBeInTheDocument();
    expect(screen.getByTestId('line-通信技术')).toBeInTheDocument();
    expect(screen.queryByText('净流入居前')).not.toBeInTheDocument();
  });

  it('expands a board to reveal its top stocks', () => {
    render(<SectorFundFlowCard payload={payloadWithDaily} language="zh" />);
    fireEvent.click(screen.getByRole('tab', { name: '日线净流入' }));

    const boardButton = screen
      .getAllByRole('button', { name: /通信技术/ })
      .find((item) => item.hasAttribute('aria-expanded'));
    expect(boardButton).toBeDefined();
    expect(boardButton).toHaveAttribute('aria-expanded', 'false');

    fireEvent.click(boardButton as HTMLElement);

    expect(boardButton).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByText('中国移动')).toBeInTheDocument();
    expect(screen.getByText('+5.50')).toBeInTheDocument();
    expect(screen.getByText('+1.23%')).toBeInTheDocument();
    expect(screen.getByText('中兴通讯')).toBeInTheDocument();
    expect(screen.getByText('-2.10')).toBeInTheDocument();

    fireEvent.click(boardButton as HTMLElement);
    expect(screen.queryByText('中国移动')).not.toBeInTheDocument();
  });

  it('shows a hint when a board has no stock data', () => {
    render(<SectorFundFlowCard payload={payloadWithDaily} language="zh" />);
    fireEvent.click(screen.getByRole('tab', { name: '日线净流入' }));

    const boardButton = screen
      .getAllByRole('button', { name: /华为概念/ })
      .find((item) => item.hasAttribute('aria-expanded'));
    fireEvent.click(boardButton as HTMLElement);

    expect(screen.getByText('暂无个股数据')).toBeInTheDocument();
  });

  it('renders a degraded placeholder when the source marks itself unavailable', () => {
    const { unmount } = render(
      <SectorFundFlowCard payload={{ sector_fund_flow_status: 'unavailable' }} language="zh" />,
    );

    expect(screen.getByText('板块资金动向')).toBeInTheDocument();
    expect(screen.getByText(/数据暂不可用/)).toBeInTheDocument();
    unmount();

    render(<SectorFundFlowCard payload={{ sectorFundFlowStatus: 'unavailable' }} language="en" />);
    expect(screen.getByText('Sector Fund Flow')).toBeInTheDocument();
    expect(screen.getByText(/temporarily unavailable/)).toBeInTheDocument();
  });

  it('switches the daily chart between 1-day, 5-day and 20-day cumulation', () => {
    render(<SectorFundFlowCard payload={payloadWithDaily} language="zh" />);
    fireEvent.click(screen.getByRole('tab', { name: '日线净流入' }));

    expect(screen.getByRole('button', { name: '近1日' })).toHaveAttribute('aria-pressed', 'true');

    fireEvent.click(screen.getByRole('button', { name: '5日累计' }));
    expect(screen.getByRole('button', { name: '5日累计' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByText(/5 日滚动累计主力净流入/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '20日累计' }));
    expect(screen.getByText(/20 日滚动累计主力净流入/)).toBeInTheDocument();
  });
});

describe('rollingSumValues', () => {
  it('cumulates full windows and skips incomplete or missing ones', () => {
    expect(rollingSumValues([1, 2, 3, 4, 5, 6], 5)).toEqual([null, null, null, null, 15, 20]);
    expect(rollingSumValues([1, null, 3, 4, 5], 3)).toEqual([null, null, null, null, 12]);
    expect(rollingSumValues([null, 2, 3], 3)).toEqual([null, null, null]);
    expect(rollingSumValues([1.005, 2.005], 2)).toEqual([null, 3.01]);
  });

  it('returns a copy of the raw values for a 1-day window', () => {
    const source = [1, null, 3];
    const result = rollingSumValues(source, 1);

    expect(result).toEqual(source);
    expect(result).not.toBe(source);
  });
});
