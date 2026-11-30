package com.sentinel.vision.alerts;

import android.app.Activity;
import android.content.SharedPreferences;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import java.net.HttpURLConnection;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import org.json.JSONObject;

/** Listens only while the opted-in phone is showing the shared dashboard app. */
final class ClassroomAlerts {
    static final String SCHOOL_ORIGIN = "https://sentinel.example.invalid";
    private static final long POLL_MS = 2500;
    private static final String ENABLED = "classroom_alerts_enabled";
    private static final String LAST_ID = "last_classroom_alert_id";
    interface Status { void update(String text); }
    interface Connection { HttpURLConnection open(String url) throws Exception; }

    private final Activity activity;
    private final SharedPreferences preferences;
    private final Status status;
    private final Connection connection;
    private final Handler handler = new Handler(Looper.getMainLooper());
    private final ExecutorService network = Executors.newSingleThreadExecutor();
    private final Runnable nextPoll = this::poll;
    private boolean active;
    private boolean hasBaseline;
    private int generation;
    private long startedElapsed;
    private String statusText = "In-app camera alerts are off.";
    // Foreground cursor starts at the latest alert when the listener opens.
    private long cursor=-1;

    ClassroomAlerts(Activity activity, SharedPreferences preferences, Status status, Connection connection) {
        this.activity = activity;
        this.preferences = preferences;
        this.status = status;
        this.connection = connection;
    }

    boolean enabled() { return preferences.getBoolean(ENABLED, false); }
    String statusText() { return statusText; }

    void enable(boolean value, String origin, boolean foreground) {
        preferences.edit().putBoolean(ENABLED, value).apply();
        update(origin, foreground);
    }

    void update(String origin, boolean foreground) {
        boolean trusted = SCHOOL_ORIGIN.equalsIgnoreCase(origin);
        boolean mayStart = enabled() && trusted && foreground && MonitorNotifications.allowed(activity);
        if (mayStart && active) return;
        generation++;
        active = mayStart;
        handler.removeCallbacks(nextPoll);
        if (!enabled()) show("In-app camera alerts are off.");
        else if (!trusted) show("In Connection, select the EE3070 dashboard to receive camera alerts.");
        else if (!MonitorNotifications.allowed(activity)) show("Allow notifications in Android settings to receive camera alerts.");
        else if (!foreground) show("In-app camera alerts resume when you return to the app.");
        else {
            hasBaseline = false;
            cursor=-1;
            startedElapsed = SystemClock.elapsedRealtime();
            show("Connecting to camera alerts…");
            handler.post(nextPoll);
        }
    }

    private void show(String text) {
        statusText = text;
        status.update(text);
    }

    private void poll() {
        if (!active) return;
        int current = generation;
        long cursorAtStart=cursor;
        network.execute(() -> {
            AlertFeed.Reply reply=null;
            try {
                String address=AlertFeed.URL+(cursorAtStart<0?"":"?after="+cursorAtStart);
                reply=AlertFeed.read(activity,connection.open(address));
            }catch(Exception ignored){ /* Retry in the next poll. */ }
            final AlertFeed.Reply result=reply;
            handler.post(()->received(current,result));
        });
    }

    private void received(int current, AlertFeed.Reply reply) {
        if (!active || current != generation) return;
        JSONObject response=null;
        long serverMillis=0;
        if(reply!=null)try {
            AlertFeed.post(activity,reply.data);
            cursor=reply.data.getLong("cursor");
            response=reply.data.optJSONObject("demo");
            serverMillis=reply.serverTime;
        }catch(Exception ignored){}
        boolean idle = response != null && "idle".equals(response.optString("phase"));
        boolean delivered = response != null && "delivered".equals(response.optString("phase"))
                && "esp32-camera-1".equals(response.optString("device_id")) && !response.isNull("id")
                && response.optString("id").matches("[A-Za-z0-9_-]{1,128}")
                && response.optDouble("created_at", 0) > 0;
        if (!idle && !delivered) {
            show("Camera alert feed unavailable. Retrying while the app is open.");
        } else {
            show("Listening for new flagged events and classroom demos.");
            if (delivered) {
                String id = response.optString("id");
                double created = response.optDouble("created_at");
                long elapsed = SystemClock.elapsedRealtime() - startedElapsed;
                long now = serverMillis > 0 ? serverMillis : System.currentTimeMillis();
                if (!id.equals(preferences.getString(LAST_ID, ""))) {
                    if (newlyDelivered(created, now, elapsed, hasBaseline) && MonitorNotifications.allowed(activity)) {
                        MonitorNotifications.classroomDemo(activity,id);
                        show("Classroom demo alert posted. Check your notification panel.");
                    }
                    // Also remember the initial baseline so it cannot reappear
                    // as a new delivery on the following foreground poll.
                    preferences.edit().putString(LAST_ID, id).apply();
                }
            }
            hasBaseline = true;
        }
        handler.postDelayed(nextPoll, POLL_MS);
    }

    static boolean newlyDelivered(double epochSeconds, long now, long foregroundMillis, boolean hasBaseline) {
        // An HTTP Date has one-second precision. On the first reply exclude the
        // ambiguous second at startup so an already-finished demo cannot replay.
        double age = now - epochSeconds * 1000.0;
        return age >= -1000 && age < 90000
                && (hasBaseline ? age <= foregroundMillis + 1000 : age + 1000 < foregroundMillis);
    }

    void close() {
        active = false;
        generation++;
        handler.removeCallbacks(nextPoll);
        network.shutdownNow();
    }
}
