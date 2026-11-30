package com.sentinel.vision.alerts;

import android.app.*;
import android.content.*;
import android.app.job.JobInfo;
import android.app.job.JobScheduler;
import android.os.Build;
import com.google.firebase.messaging.FirebaseMessaging;

/** The existing EE3070 Monitor project's opt-in photo alert subscription. */
public final class MonitorNotifications {
    public static final String TOPIC = "ee3070_demo_369c2e670ec936667497e00caf78897d";
    public static final String CHANNEL = "camera_updates";
    private MonitorNotifications() {}

    public static boolean enabled(Context context) {
        // Keep the original MainActivity preference file for in-place upgrades.
        return context.getSharedPreferences("MainActivity", 0).getBoolean("enabled", false);
    }
    public static void setEnabled(Context context, boolean enabled) {
        context.getSharedPreferences("MainActivity", 0).edit().putBoolean("enabled", enabled).apply();
    }
    private static final int JOB = 30705;
    private static SharedPreferences prefs(Context context) {
        return context.getSharedPreferences("monitor_checks",Context.MODE_PRIVATE);
    }
    public static boolean backgroundChecks(Context context) {
        return prefs(context).getBoolean("enabled",false);
    }
    public static synchronized void setBackgroundChecks(Context context,boolean enabled) {
        SharedPreferences p=prefs(context);
        if(enabled&&!p.getBoolean("enabled",false))
            p.edit().putLong("since",System.currentTimeMillis()/1000L).remove("cursor").apply();
        p.edit().putBoolean("enabled",enabled).apply();
        JobScheduler scheduler=context.getSystemService(JobScheduler.class);
        if(!enabled){scheduler.cancel(JOB);return;}
        if(scheduler.getPendingJob(JOB)==null){
            JobInfo job=new JobInfo.Builder(JOB,new ComponentName(context,AlertCheckJob.class))
                .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY).setPeriodic(15*60*1000L)
                .setPersisted(true).build();
            scheduler.schedule(job);
        }
    }
    public static void restoreBackgroundChecks(Context context) {
        if(backgroundChecks(context)||(!prefs(context).contains("enabled")&&enabled(context)))
            setBackgroundChecks(context,true);
    }
    static synchronized long[] bookmark(Context context) {
        SharedPreferences p=prefs(context);
        return new long[]{p.getLong("since",0),p.getLong("cursor",0)};
    }
    static synchronized void advance(Context context,long since,long cursor) {
        SharedPreferences p=prefs(context);
        if(backgroundChecks(context)&&p.getLong("since",0)==since&&cursor>p.getLong("cursor",0))
            p.edit().putLong("cursor",cursor).apply();
    }
    public static void channel(Context context) {
        NotificationChannel channel = new NotificationChannel(CHANNEL, "Camera photo alerts", NotificationManager.IMPORTANCE_HIGH);
        channel.setDescription("EE3070 project photo notifications");
        channel.enableVibration(true);
        channel.setLockscreenVisibility(Notification.VISIBILITY_PRIVATE);
        context.getSystemService(NotificationManager.class).createNotificationChannel(channel);
    }
    public static boolean allowed(Context context) {
        channel(context);
        NotificationManager manager = context.getSystemService(NotificationManager.class);
        return manager.areNotificationsEnabled() && manager.getNotificationChannel(CHANNEL).getImportance() != NotificationManager.IMPORTANCE_NONE;
    }
    public static synchronized void show(Context context, String title, String body, String report, boolean test) {
        if(!allowed(context))return;
        if(!test && report!=null && report.matches("[a-f0-9]{64}")){
            SharedPreferences prefs=prefs(context);
            java.util.ArrayList<String> seen=new java.util.ArrayList<>();
            String saved=prefs.getString("seen","");
            if(!saved.isEmpty())java.util.Collections.addAll(seen,saved.split(","));
            if(seen.contains(report))return;
            show(context,title,body,report,3070);
            seen.add(report);
            if(seen.size()>256)seen.remove(0);
            prefs.edit().putString("seen",android.text.TextUtils.join(",",seen)).apply();
            return;
        }
        show(context, title, body, report, test ? 3071 : 3070);
    }
    static void classroomDemo(Context context) {
        show(context, "EE3070 classroom demo", "Your camera checked in for the simulated alarm. Open the dashboard to see its AI assessment.", null, 3072);
    }
    static synchronized void classroomDemo(Context context,String id) {
        if(!allowed(context)||id.equals(prefs(context).getString("last_demo","")))return;
        classroomDemo(context);
        prefs(context).edit().putString("last_demo",id).apply();
    }
    private static void show(Context context, String title, String body, String report, int notificationId) {
        channel(context);
        if (!allowed(context)) return;
        Intent open = new Intent(context, MainActivity.class).addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP | Intent.FLAG_ACTIVITY_SINGLE_TOP);
        open.putExtra("from_notification", true);
        if (report != null && report.matches("[a-f0-9]{64}")) {
            open.putExtra("report_id", report);
            open.setData(android.net.Uri.parse("sentinel:report/"+report));
        }
        PendingIntent pending = PendingIntent.getActivity(context, notificationId, open, PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        Notification publicVersion = new Notification.Builder(context, CHANNEL)
            .setSmallIcon(android.R.drawable.ic_menu_camera).setContentTitle("Sentinel Monitor")
            .setContentText("Open the app to view your camera update.").build();
        Notification notification = new Notification.Builder(context, CHANNEL)
            .setSmallIcon(android.R.drawable.ic_menu_camera)
            .setContentTitle(title == null || title.isEmpty() ? "Camera update" : title)
            .setContentText(body == null ? "Open the dashboard to view the update." : body)
            .setStyle(new Notification.BigTextStyle().bigText(body))
            .setAutoCancel(true).setContentIntent(pending)
            .setVisibility(Notification.VISIBILITY_PRIVATE).setPublicVersion(publicVersion).build();
        context.getSystemService(NotificationManager.class).notify(open.getData()==null?null:report, notificationId, notification);
    }
}
