-- PostgreSQL, revision 0003. Read-only counts, no patient details.
-- Have the scheduling lead reconcile flagged reservations before migration.
BEGIN READ ONLY;
WITH visits AS (
    SELECT a.id, a.patient_id, a.doctor_id, a.clinical_service_id, a.time_slot_id,
           a.scheduled_at AS starts_at,
           a.scheduled_at + COALESCE(
               t.end_time - t.start_time,
               CASE WHEN s.duration ~ '^[0-9]+ min'
                    THEN substring(s.duration from '^[0-9]+')::integer * interval '1 minute' END,
               interval '45 minutes'
           ) AS ends_at,
           t.is_booked,
           t.doctor_id AS slot_doctor
    FROM appointments a
    LEFT JOIN time_slots t ON t.id = a.time_slot_id
    LEFT JOIN clinical_services s ON s.id = a.clinical_service_id
    WHERE a.status::text NOT IN ('AUTO_CANCELLED','CANCELLED_BY_PATIENT','CANCELLED_BY_STAFF')
)
SELECT 'occupied slot without active visit' AS issue, count(*) AS affected
FROM time_slots t
WHERE t.is_booked AND NOT EXISTS (SELECT 1 FROM visits v WHERE v.time_slot_id = t.id)
UNION ALL
SELECT 'invalid interval', count(*) FROM visits WHERE ends_at <= starts_at
UNION ALL
SELECT 'future visit without matching occupied slot', count(*) FROM visits
WHERE starts_at > now() AND (is_booked IS NOT TRUE OR doctor_id IS NULL OR slot_doctor IS DISTINCT FROM doctor_id)
UNION ALL
SELECT 'overlapping visit pairs', count(*) FROM visits a JOIN visits b
ON a.id < b.id AND a.starts_at < b.ends_at AND a.ends_at > b.starts_at
AND (a.doctor_id = b.doctor_id OR a.patient_id = b.patient_id OR a.clinical_service_id = b.clinical_service_id);
ROLLBACK;
