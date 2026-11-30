package com.sentinel.vision.alerts;

import android.app.job.JobService;
import android.app.job.JobParameters;
import android.os.Handler;
import android.os.Looper;
import java.net.HttpURLConnection;
import java.net.URL;

/** Android schedules the check when connectivity and power conditions permit. */
public class AlertCheckJob extends JobService {
    private final Handler main=new Handler(Looper.getMainLooper());
    private volatile int generation;
    @Override public boolean onStartJob(JobParameters params){
        if(!MonitorNotifications.backgroundChecks(this)||!MonitorNotifications.allowed(this))return false;
        final int current=++generation;
        new Thread(()->{
            boolean retry=false;
            try{
                long[] mark=MonitorNotifications.bookmark(this);
                for(int page=0;page<5;page++){
                    String path=AlertFeed.URL+"?after="+mark[1]+"&since="+mark[0];
                    AlertFeed.Reply reply=AlertFeed.read(this,(HttpURLConnection)new URL(path).openConnection());
                    if(current!=generation) return;
                    if(!MonitorNotifications.backgroundChecks(this)||!MonitorNotifications.allowed(this))break;
                    AlertFeed.post(this,reply.data);
                    mark[1]=reply.data.getLong("cursor");
                    MonitorNotifications.advance(this,mark[0],mark[1]);
                    if(!reply.data.optBoolean("more"))break;
                }
            }catch(Exception error){retry=true;}
            final boolean retryLater=retry;
            main.post(()->{if(current==generation)jobFinished(params,retryLater);});
        },"sentinel-camera-check").start();
        return true;
    }
    @Override public boolean onStopJob(JobParameters params){generation++;return MonitorNotifications.backgroundChecks(this);}
}
