package com.sentinel.vision.alerts;

import android.app.*;
import android.content.*;
import android.os.*;
import org.json.JSONObject;
import java.net.*;
import java.util.concurrent.*;

/** Short, visible phone-side camera watch started explicitly by the user. */
public final class DemoWatchService extends Service {
    private static final String CHANNEL="demo_watch";
    private static final int NOTIFICATION=3080;
    private static final long LIMIT=TimeUnit.MINUTES.toMillis(30);
    private static volatile boolean active;
    private final Handler main=new Handler(Looper.getMainLooper());
    private final ExecutorService io=Executors.newSingleThreadExecutor();
    private final Runnable end=this::stopSelf;
    private PowerManager.WakeLock wake;
    private long started;
    private long cursor=-1;
    private boolean baseline;
    private String lastDemo="";

    public static void start(Context context){
        context.startForegroundService(new Intent(context,DemoWatchService.class));
    }
    public static void stop(Context context){context.stopService(new Intent(context,DemoWatchService.class));}
    public static boolean running(Context context){return active;}
    @Override public IBinder onBind(Intent intent){return null;}
    @Override public int onStartCommand(Intent intent,int flags,int startId){
        if(intent!=null&&"stop".equals(intent.getAction())){stopSelf();return START_NOT_STICKY;}
        if(active)return START_NOT_STICKY;
        NotificationManager manager=getSystemService(NotificationManager.class);
        manager.createNotificationChannel(new NotificationChannel(CHANNEL,"Live camera watch",NotificationManager.IMPORTANCE_LOW));
        PendingIntent cancel=PendingIntent.getService(this,3080,new Intent(this,DemoWatchService.class).setAction("stop"),
            PendingIntent.FLAG_IMMUTABLE|PendingIntent.FLAG_UPDATE_CURRENT);
        PendingIntent open=PendingIntent.getActivity(this,3081,new Intent(this,MainActivity.class).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP),
            PendingIntent.FLAG_IMMUTABLE|PendingIntent.FLAG_UPDATE_CURRENT);
        Notification display=new Notification.Builder(this,CHANNEL).setSmallIcon(android.R.drawable.ic_menu_camera)
            .setContentTitle("Sentinel live camera watch").setContentText("Checking for new suspicious reports and classroom demos.")
            .setContentIntent(open).setOngoing(true).setOnlyAlertOnce(true)
            .addAction(new Notification.Action.Builder(null,"Stop",cancel).build()).build();
        startForeground(NOTIFICATION,display);
        if(!MonitorNotifications.allowed(this)){stopSelf();return START_NOT_STICKY;}
        active=true;
        started=SystemClock.elapsedRealtime();
        wake=getSystemService(PowerManager.class).newWakeLock(PowerManager.PARTIAL_WAKE_LOCK,"Sentinel:DemoWatch");
        wake.acquire(LIMIT);
        main.postDelayed(end,LIMIT);
        poll();
        return START_NOT_STICKY;
    }
    private void poll(){
        if(!active)return;
        if(!MonitorNotifications.allowed(this)||SystemClock.elapsedRealtime()-started>=LIMIT){stopSelf();return;}
        final long after=cursor;
        io.execute(()->{
            AlertFeed.Reply result=null;
            try{
                String url=AlertFeed.URL+(after<0?"":"?after="+after);
                result=AlertFeed.read(this,(HttpURLConnection)new URL(url).openConnection());
            }catch(Exception ignored){ /* Retry during the visible watch. */ }
            final AlertFeed.Reply reply=result;
            main.post(()->received(reply));
        });
    }
    private void received(AlertFeed.Reply reply){
        if(!active||io.isShutdown())return;
        if(reply!=null)try{
            AlertFeed.post(this,reply.data);
            cursor=reply.data.getLong("cursor");
            JSONObject demo=reply.data.optJSONObject("demo");
            if(demo!=null&&"delivered".equals(demo.optString("phase"))&&"esp32-camera-1".equals(demo.optString("device_id"))){
                String id=demo.optString("id","");
                if(!id.equals(lastDemo)&&id.matches("[A-Za-z0-9_-]{1,128}")&&
                    ClassroomAlerts.newlyDelivered(demo.optDouble("created_at",0),
                        reply.serverTime>0?reply.serverTime:System.currentTimeMillis(),SystemClock.elapsedRealtime()-started,baseline))
                    MonitorNotifications.classroomDemo(this,id);
                lastDemo=id;
            }
            baseline=true;
        }catch(Exception ignored){}
        main.postDelayed(this::poll,3000);
    }
    @Override public void onTimeout(int startId,int fgsType){stopSelf();}
    @Override public void onDestroy(){
        active=false;
        main.removeCallbacksAndMessages(null);
        io.shutdownNow();
        if(wake!=null&&wake.isHeld())wake.release();
        stopForeground(STOP_FOREGROUND_REMOVE);
        super.onDestroy();
    }
}
