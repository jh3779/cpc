import type { ReactNode } from 'react'

export type Column<Row> = { key: string; header: string; cell: (row: Row) => ReactNode }

type DataTableProps<Row> = {
  caption: string // 화면에는 보이지 않고 화면 낭독기가 읽는 표 이름
  columns: Column<Row>[]
  rows: Row[]
  rowKey: (row: Row) => string
  empty?: ReactNode
}

// 좁은 화면에서는 한 줄이 카드처럼 접히고, 각 칸 앞에 열 이름이 붙는다.
function DataTable<Row>({ caption, columns, rows, rowKey, empty = '표시할 항목이 없어요.' }: DataTableProps<Row>) {
  if (rows.length === 0) return <p className="py-7 text-center text-muted">{empty}</p>
  return (
    <table className="w-full border-collapse text-left text-caption max-tablet:block">
      <caption className="sr-only">{caption}</caption>
      <thead className="max-tablet:sr-only">
        <tr>
          {columns.map((column) => (
            <th key={column.key} scope="col" className="bg-soft px-[9px] py-3 font-medium whitespace-nowrap text-muted">
              {column.header}
            </th>
          ))}
        </tr>
      </thead>
      <tbody className="max-tablet:block">
        {rows.map((row) => (
          <tr key={rowKey(row)} className="border-b border-line last:border-0 max-tablet:block max-tablet:py-2.5">
            {columns.map((column) => (
              <td
                key={column.key}
                data-label={column.header}
                className="px-[9px] py-[15px] wrap-anywhere max-tablet:flex max-tablet:justify-between max-tablet:gap-4 max-tablet:px-0 max-tablet:py-[5px] max-tablet:before:flex-none max-tablet:before:text-muted max-tablet:before:content-[attr(data-label)]"
              >
                <div>{column.cell(row)}</div>
              </td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  )
}

export default DataTable
