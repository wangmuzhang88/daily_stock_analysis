/**
 * 计算滚动累计值；窗口内存在缺失值时返回 null，避免用部分数据冒充完整窗口。
 */
export const rollingSumValues = (
  values: Array<number | null>,
  windowSize: number,
): Array<number | null> => {
  if (windowSize <= 1) return [...values];
  return values.map((_, index) => {
    if (index + 1 < windowSize) return null;
    let sum = 0;
    for (let offset = index - windowSize + 1; offset <= index; offset += 1) {
      const value = values[offset];
      if (typeof value !== 'number') return null;
      sum += value;
    }
    return Math.round(sum * 100) / 100;
  });
};
