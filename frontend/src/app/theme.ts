import type { ThemeConfig } from "antd";

export const theme: ThemeConfig = {
  token: {
    colorPrimary: "#2563EB",
    colorText: "#18181B",
    colorTextSecondary: "#71717A",
    colorTextTertiary: "#A1A1AA",
    colorBorder: "#E4E4E7",
    colorBorderSecondary: "#F4F4F5",
    colorBgLayout: "#FAFAFA",
    colorSuccess: "#16A34A",
    colorError: "#DC2626",
    fontSize: 13,
    borderRadius: 8,
    fontFamily:
      "Inter, ui-sans-serif, system-ui, -apple-system, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif",
  },
  components: {
    Layout: { headerBg: "#FFFFFF", siderBg: "#FFFFFF", bodyBg: "#FAFAFA", headerHeight: 56, headerPadding: "0 20px" },
    Menu: { itemBg: "#FFFFFF", itemSelectedBg: "#F4F4F5", itemSelectedColor: "#18181B", itemBorderRadius: 6 },
    Table: { headerBg: "#FAFAFA", headerColor: "#71717A", fontSize: 13, cellPaddingBlock: 10 },
    Card: { borderRadiusLG: 12 },
  },
};
