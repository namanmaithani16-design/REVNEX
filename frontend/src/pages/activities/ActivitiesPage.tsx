import { ActivityTimeline } from '../../components/activities/ActivityTimeline'
import { PageHeader } from '../../components/PageHeader'

/** Organization-wide activity history (Sprint 4B). */
export function ActivitiesPage() {
  return (
    <>
      <PageHeader
        title="Activities"
        description="Every call, meeting, email and note logged in this organization, newest first."
      />
      <ActivityTimeline showOwnerFilter />
    </>
  )
}
