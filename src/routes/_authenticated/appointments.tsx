import { createFileRoute } from "@tanstack/react-router";
import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CalendarDays, Clock3, MapPin, Loader2 } from "lucide-react";
import { PageHeader } from "@/components/PageHeader";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Textarea } from "@/components/ui/textarea";
import {
  apiGetMyAppointments,
  apiGetSlots,
  apiRequestCancellation,
  apiRequestReschedule,
  fmtDate,
  fmtTime,
  getToken,
  type AppointmentOut,
  type SlotOut,
} from "@/lib/backend";
import { demoAppointments, formatDisplayDate, StatusPill } from "@/components/portal-ui";
import { useAuth } from "@/lib/auth";

interface NormalizedAppointment {
  id: string;
  ref_code: string | null;
  lecturerName: string;
  lecturerDepartment: string | null;
  dateStr: string;
  timeStr: string;
  location: string;
  purpose: string;
  status: string;
  lecturerNote: string | null;
}

export const Route = createFileRoute("/_authenticated/appointments")({
  head: () => ({ meta: [{ title: "My Appointments — UMAppoint" }] }),
  component: function AppointmentsPage() {
    const { me, isPreview } = useAuth();
    const [filter, setFilter] = useState("All");
    const queryClient = useQueryClient();

    // Cancellation dialog state
    const [cancelTarget, setCancelTarget] = useState<NormalizedAppointment | null>(null);
    const [cancelReason, setCancelReason] = useState("");

    // Reschedule dialog state
    const [rescheduleTarget, setRescheduleTarget] = useState<AppointmentOut | null>(null);
    const [availableSlots, setAvailableSlots] = useState<SlotOut[]>([]);
    const [slotsLoading, setSlotsLoading] = useState(false);
    const [selectedSlotId, setSelectedSlotId] = useState<string>("");
    const [rescheduleReason, setRescheduleReason] = useState("");

    const hasToken = !!getToken();

    // ── Fetch from FastAPI backend only when logged in with a real token ───
    const { data: realAppointments, isLoading } = useQuery({
      queryKey: ["my-appointments"],
      queryFn: apiGetMyAppointments,
      enabled: !isPreview && hasToken && me?.role === "student",
      retry: false,
    });

    const cancelMutation = useMutation({
      mutationFn: ({ id, reason }: { id: string; reason: string }) => apiRequestCancellation(id, reason),
      onSuccess: () => {
        queryClient.invalidateQueries({ queryKey: ["my-appointments"] });
        queryClient.invalidateQueries({ queryKey: ["notifications"] });
        toast.success("Cancellation request sent to the lecturer.");
        setCancelTarget(null);
        setCancelReason("");
      },
      onError: (error) => toast.error(error instanceof Error ? error.message : "Unable to request cancellation."),
    });
    const rescheduleMutation = useMutation({
      mutationFn: ({ id, slotId, reason }: { id: string; slotId: string; reason: string }) =>
        apiRequestReschedule(id, slotId, reason),
      onSuccess: () => {
        queryClient.invalidateQueries({ queryKey: ["my-appointments"] });
        queryClient.invalidateQueries({ queryKey: ["notifications"] });
        toast.success("Rescheduling request sent to the lecturer.");
        setRescheduleTarget(null);
        setSelectedSlotId("");
        setRescheduleReason("");
      },
      onError: (error) => toast.error(error instanceof Error ? error.message : "Unable to request rescheduling."),
    });

    async function openRescheduleDialog(appointment: AppointmentOut) {
      setRescheduleTarget(appointment);
      setSelectedSlotId("");
      setRescheduleReason("");
      setAvailableSlots([]);
      setSlotsLoading(true);
      try {
        const slots = (await apiGetSlots(appointment.lecturer_id)).filter(
          (slot) => slot.open && slot.id !== appointment.slot_id,
        );
        setAvailableSlots(slots);
      } catch (error) {
        toast.error(error instanceof Error ? error.message : "Unable to load available slots.");
        setRescheduleTarget(null);
      } finally {
        setSlotsLoading(false);
      }
    }

    const items: NormalizedAppointment[] = useMemo(() => {
      // 1. If real appointments are loaded from FastAPI:
      if (!isPreview && hasToken && realAppointments !== undefined) {
        return realAppointments
          .filter((a) => {
            if (filter === "All") return true;
            return a.status.toLowerCase() === filter.toLowerCase();
          })
          .map((a) => ({
            id: a.id,
            ref_code: a.ref_code,
            lecturerName: a.lecturer_name
              ? (a.lecturer_title && !a.lecturer_name.toLowerCase().startsWith(a.lecturer_title.toLowerCase())
                  ? `${a.lecturer_title} ${a.lecturer_name}`
                  : a.lecturer_name)
              : a.ref_code
                ? `Ref: ${a.ref_code}`
                : `Appointment #${a.id.slice(0, 8)}`,
            lecturerDepartment: a.lecturer_department ?? null,
            dateStr: fmtDate(a.appointment_date),
            timeStr: `${fmtTime(a.start_time)} – ${fmtTime(a.end_time)}`,
            location: a.location || "Office",
            purpose: a.purpose,
            status: a.status,
            lecturerNote: a.lecturer_note,
          }));
      }

      // Do not display sample records for authenticated users.
      if (!isPreview && hasToken && me?.role === "student") return [];

      // Preview mode only: show sample appointments.
      return demoAppointments
        .filter((a) => {
          if (filter === "All") return true;
          return a.status.toLowerCase() === filter.toLowerCase();
        })
        .map((d) => ({
          id: d.id,
          ref_code: null,
          lecturerName: d.title && !d.name.toLowerCase().startsWith(d.title.toLowerCase())
            ? `${d.title} ${d.name}`
            : d.name,
          lecturerDepartment: null,
          dateStr: formatDisplayDate(d.date),
          timeStr: d.time,
          location: d.location || "Office",
          purpose: d.purpose,
          status: d.status,
          lecturerNote: null,
        }));
    }, [realAppointments, filter, isPreview, hasToken]);

    const tone = (status: string) => {
      const s = status.toLowerCase();
      if (s === "approved") return "success" as const;
      if (s === "pending") return "warning" as const;
      if (s === "rejected") return "danger" as const;
      return "info" as const;
    };

    return (
      <div>
        <PageHeader
          title="My Appointments"
          subtitle="Keep track of your scheduled consultations and request statuses."
        />

        <div className="mb-5 flex flex-wrap gap-2">
          {["All", "Pending", "Approved", "Rejected"].map((item) => (
            <Button
              key={item}
              size="sm"
              variant={filter === item ? "default" : "outline"}
              onClick={() => setFilter(item)}
            >
              {item}
            </Button>
          ))}
        </div>

        {isLoading ? (
          <div className="flex items-center justify-center p-12">
            <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" />
          </div>
        ) : items.length === 0 ? (
          <div className="rounded-xl border border-dashed bg-card p-10 text-center">
            <p className="font-medium text-foreground">No {filter.toLowerCase()} appointments</p>
            <p className="mt-1 text-sm text-muted-foreground">
              Book consultations from the &quot;Find Lecturers&quot; page to see them here.
            </p>
          </div>
        ) : (
          <div className="space-y-3">
            {items.map((a) => (
              <article key={a.id} className="rounded-xl border bg-card p-5 shadow-card">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div>
                    <div className="flex items-center gap-2">
                      <p className="font-semibold text-foreground text-base">{a.lecturerName}</p>
                      {a.ref_code && (
                        <span className="rounded bg-muted px-2 py-0.5 text-xs font-mono text-muted-foreground">
                          {a.ref_code}
                        </span>
                      )}
                    </div>
                    {a.lecturerDepartment && (
                      <p className="mt-0.5 text-xs text-muted-foreground">{a.lecturerDepartment}</p>
                    )}
                  </div>
                  <StatusPill tone={tone(a.status)}>{a.status.toUpperCase()}</StatusPill>
                </div>

                <div className="mt-4 grid gap-2 text-sm text-muted-foreground md:grid-cols-3">
                  <span className="flex items-center gap-2">
                    <CalendarDays className="h-4 w-4 text-primary" />
                    {a.dateStr}
                  </span>
                  <span className="flex items-center gap-2">
                    <Clock3 className="h-4 w-4 text-primary" />
                    {a.timeStr}
                  </span>
                  <span className="flex items-center gap-2">
                    <MapPin className="h-4 w-4 text-primary" />
                    {a.location}
                  </span>
                </div>

                <p className="mt-4 text-sm text-foreground">
                  <span className="font-medium">Purpose: </span> {a.purpose}
                </p>

                {(a.status.toLowerCase() === "pending" || a.status.toLowerCase() === "approved") && (
                  <div className="mt-4 flex flex-wrap gap-2">
                    {a.status.toLowerCase() === "approved" &&
                      realAppointments?.some((item) => item.id === a.id) && (
                        <Button
                          size="sm"
                          variant="outline"
                          disabled={rescheduleMutation.isPending}
                          onClick={() => {
                            const appointment = realAppointments?.find((item) => item.id === a.id);
                            if (appointment) void openRescheduleDialog(appointment);
                          }}
                        >
                          Request reschedule
                        </Button>
                      )}
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={cancelMutation.isPending}
                      onClick={() => {
                        if (isPreview || !hasToken) {
                          toast.info("Sign in with a student account to submit cancellation requests.");
                          return;
                        }
                        setCancelReason("");
                        setCancelTarget(a);
                      }}
                    >
                      Request cancellation
                    </Button>
                  </div>
                )}
                {a.lecturerNote && (
                  <p className="mt-2 text-xs italic text-muted-foreground">
                    Lecturer response note: {a.lecturerNote}
                  </p>
                )}
              </article>
            ))}
          </div>
        )}

        {/* Cancellation Request Dialog */}
        <Dialog open={!!cancelTarget} onOpenChange={(open) => !open && setCancelTarget(null)}>
          <DialogContent>
            <DialogHeader>
              <DialogTitle>Request cancellation</DialogTitle>
              <DialogDescription>
                {cancelTarget
                  ? `Cancel your consultation with ${cancelTarget.lecturerName} on ${cancelTarget.dateStr} (${cancelTarget.timeStr}).`
                  : "Provide a reason for cancelling this consultation."}
              </DialogDescription>
            </DialogHeader>
            <div className="space-y-2 py-2">
              <label className="text-sm font-medium text-foreground" htmlFor="cancel-reason">
                Reason for cancellation
              </label>
              <Textarea
                id="cancel-reason"
                rows={3}
                value={cancelReason}
                onChange={(e) => setCancelReason(e.target.value)}
                placeholder="Please explain why you need to cancel (at least 5 characters)..."
              />
              {cancelReason.trim().length > 0 && cancelReason.trim().length < 5 && (
                <p className="text-xs text-destructive">Please enter at least 5 characters.</p>
              )}
            </div>
            <DialogFooter>
              <Button variant="outline" onClick={() => setCancelTarget(null)} disabled={cancelMutation.isPending}>
                Keep booking
              </Button>
              <Button
                variant="destructive"
                disabled={cancelMutation.isPending || cancelReason.trim().length < 5}
                onClick={() => {
                  if (cancelTarget) {
                    cancelMutation.mutate({ id: cancelTarget.id, reason: cancelReason.trim() });
                  }
                }}
              >
                {cancelMutation.isPending ? "Submitting..." : "Submit cancellation"}
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>

        {/* Reschedule Request Dialog */}
        <Dialog open={!!rescheduleTarget} onOpenChange={(open) => !open && setRescheduleTarget(null)}>
          <DialogContent className="max-w-lg">
            <DialogHeader>
              <DialogTitle>Request reschedule</DialogTitle>
              <DialogDescription>
                Choose a new open consultation slot and provide your reason.
              </DialogDescription>
            </DialogHeader>
            <div className="space-y-4 py-2">
              <div className="space-y-2">
                <p className="text-sm font-medium text-foreground">Available slots</p>
                {slotsLoading ? (
                  <div className="flex items-center gap-2 py-4 text-sm text-muted-foreground">
                    <Loader2 className="h-4 w-4 animate-spin" />
                    Loading available slots…
                  </div>
                ) : availableSlots.length === 0 ? (
                  <p className="rounded-lg border border-dashed p-4 text-sm text-muted-foreground">
                    This lecturer currently has no other open consultation slots.
                  </p>
                ) : (
                  <div className="max-h-52 space-y-2 overflow-y-auto pr-1">
                    {availableSlots.slice(0, 20).map((slot) => {
                      const active = selectedSlotId === slot.id;
                      return (
                        <button
                          key={slot.id}
                          type="button"
                          onClick={() => setSelectedSlotId(slot.id)}
                          className={`w-full rounded-lg border p-3 text-left text-sm transition-colors ${
                            active
                              ? "border-primary bg-primary-soft/50 ring-1 ring-primary"
                              : "border-border bg-card hover:bg-muted/50"
                          }`}
                        >
                          <p className="font-medium text-foreground">
                            {fmtDate(slot.slot_date)} · {fmtTime(slot.start_time)} – {fmtTime(slot.end_time)}
                          </p>
                          <p className="text-xs text-muted-foreground">{slot.location}</p>
                        </button>
                      );
                    })}
                  </div>
                )}
              </div>

              <div className="space-y-2">
                <label className="text-sm font-medium text-foreground" htmlFor="reschedule-reason">
                  Reason for rescheduling
                </label>
                <Textarea
                  id="reschedule-reason"
                  rows={3}
                  value={rescheduleReason}
                  onChange={(e) => setRescheduleReason(e.target.value)}
                  placeholder="Why do you need to reschedule? (At least 5 characters)"
                />
                {rescheduleReason.trim().length > 0 && rescheduleReason.trim().length < 5 && (
                  <p className="text-xs text-destructive">Please enter at least 5 characters.</p>
                )}
              </div>
            </div>
            <DialogFooter>
              <Button variant="outline" onClick={() => setRescheduleTarget(null)} disabled={rescheduleMutation.isPending}>
                Cancel
              </Button>
              <Button
                disabled={
                  rescheduleMutation.isPending ||
                  !selectedSlotId ||
                  rescheduleReason.trim().length < 5
                }
                onClick={() => {
                  if (rescheduleTarget && selectedSlotId) {
                    rescheduleMutation.mutate({
                      id: rescheduleTarget.id,
                      slotId: selectedSlotId,
                      reason: rescheduleReason.trim(),
                    });
                  }
                }}
              >
                {rescheduleMutation.isPending ? "Submitting..." : "Submit request"}
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      </div>
    );
  },
});
