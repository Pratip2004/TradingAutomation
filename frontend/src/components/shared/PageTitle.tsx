import { Breadcrumb, Typography } from "antd";
import { useEffect, type ReactNode } from "react";
import { Link } from "react-router-dom";

const { Title, Text } = Typography;

export type Crumb = { title: string; link?: string };

export function PageTitle({
  title,
  pageTitle,
  subtitle,
  extra,
}: {
  title: string;
  pageTitle?: Crumb[];
  subtitle?: ReactNode;
  extra?: ReactNode;
}) {
  useEffect(() => {
    document.title = `${title} · IndAlgo`;
  }, [title]);
  return (
    <div className="mb-5">
      {pageTitle && pageTitle.length > 1 && (
        <Breadcrumb
          className="mb-2 text-xs"
          items={pageTitle.map((c) => ({ title: c.link ? <Link to={c.link}>{c.title}</Link> : c.title }))}
        />
      )}
      <div className="flex items-center justify-between gap-4 flex-wrap">
        <div>
          <Title level={4} className="!mb-0 !text-[20px] !font-semibold">
            {title}
          </Title>
          {subtitle && (
            <Text type="secondary" className="text-xs">
              {subtitle}
            </Text>
          )}
        </div>
        {extra && <div className="flex items-center gap-2">{extra}</div>}
      </div>
    </div>
  );
}
