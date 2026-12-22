import type { ReactNode } from 'react'
import styles from './DataTable.module.css'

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
  if (rows.length === 0) return <p className={styles.empty}>{empty}</p>
  return (
    <table className={styles.table}>
      <caption className={styles.caption}>{caption}</caption>
      <thead>
        <tr>
          {columns.map((column) => (
            <th key={column.key} scope="col">
              {column.header}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {rows.map((row) => (
          <tr key={rowKey(row)}>
            {columns.map((column) => (
              <td key={column.key} data-label={column.header}>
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
