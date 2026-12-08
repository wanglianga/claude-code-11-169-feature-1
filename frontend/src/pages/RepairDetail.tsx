import { useParams } from 'react-router-dom'
import RepairPanel from '../components/RepairPanel'

export default function RepairDetailPage() {
  const { id } = useParams<{ id: string }>()
  return (
    <>
      <div className="page-head">
        <h1>维修单详情与处理</h1>
        <p>诊断与许可、维修或自助步骤、模块履历、实际检查、异议与保障复核均在此留痕；不同角色看到各自可执行的操作。</p>
      </div>
      {id && <RepairPanel repairId={id} />}
    </>
  )
}
