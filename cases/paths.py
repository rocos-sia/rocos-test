"""Talon-only bounded paths, shared between the HTTP and Lua entry points."""
import math
from cases.basic import require, evidence
from cases.extended import script, lease
from cases.owned import TestClient, SEED, LINE, LUA_PATHS, pose, xyz, joints, fault, is_close


def command_for(t,name):
    start=t.client.state()["flange"]
    x,y,z=xyz(start)
    if name=="movel_fk":
        body=dict(joints=[0,.18,0,-.36,0,.18,.025],**LINE)
        target=t.preview("MoveL_FK",**body)
    elif name.startswith("movec"):
        # v3 preview supports linear and joint motions only. Preflight two
        # intermediate line targets, and verify the circle on actual feedback.
        r=.003
        target=pose(x+r,y-r,z,start["orientation"])
        via=pose(x+r*(1-math.sqrt(.5)),y-r*math.sqrt(.5),z,start["orientation"])
        for point in (via,target):
            t.preview("MoveL",pose=point,**LINE)
        body=dict(pose_start=start,**LINE)
        if name=="movec-center":
            body.update(center_frame=pose(x+r,y,z),theta=math.pi/2)
        else:
            body.update(pose_via=via,pose_goal=target)
    else:
        target=pose(x,y+.003,z,start["orientation"])
        body=dict(pose=target,**(LINE if name=="movel" else dict(velocity=.1,acceleration=.5,jerk=2)))
        t.preview("MoveL" if name=="movel" else "MoveJ_IK",**body)
    return body,target


def run_path(t,name,lua):
    t.move(SEED)
    body,target=command_for(t,name)
    before=t.client.state()
    t.row.update(path_start=before["flange"],target=target)
    if lua:
        script(t.stack,"lua-"+name,t.row,t.folder,already_owned=True)
    else:
        path=name.split("-")[0]
        t.call(path,{},reject=1001)
        unchanged=t.client.state()
        require(unchanged["robot_state"]=="STOPPED" and is_close(joints(before),joints(unchanged),.0005),
                "Malformed motion affected the fixture")
        t.call(path,body)
        t.wait("RUNNING")
        done=t.call("wait_move",{})
        require(done["robot_state"]=="STOPPED" and not done["motion_busy"],"WaitMove returned early")
    t.wait("STOPPED")
    final=t.client.state()
    t.row["actual"]=final["flange"]
    q0=target["orientation"]
    q1=final["flange"]["orientation"]
    dot=abs(sum(q0[k]*q1[k] for k in "xyzw"))
    require(is_close(xyz(final["flange"]),xyz(target),.001) and dot>math.cos(.005/2)
            and not is_close(joints(before),joints(final),.0001),"Incorrect flange endpoint or stationary axes")


def execute_lua(stack,case,row,folder):
    t=TestClient(stack,row,folder)
    with lease(stack,True):
        if case in LUA_PATHS:
            run_path(t,LUA_PATHS[case],True)
            return
        if case=="lua-reset":
            fault(t)
        else:
            q=[.03]+[0]*6
            command=dict(joints=q,velocity=.005,acceleration=.5,jerk=2)
            t.preview("MoveJ",**command)
            t.call("movej",command)
            t.wait("RUNNING")
            stack.wait("feedback before interrupt",lambda:joints(t.client.state())[0]>.001)
        script(stack,case,row,folder,already_owned=True)
        if case=="lua-reset":
            t.wait("IDLE")
            require(not t.client.state()["is_enabled"] and t.client.state()["work_mode"]=="position","Unsafe reset")
        else:
            t.wait("STOPPED")
            actual=joints(t.client.state())[0]
            require(abs(actual-.03)<.001 if case=="lua-pause-resume" else 0<actual<.029,
                    "Wrong interruption endpoint")
