$mesh1=$ARGV[0];
$x1=substr($mesh1,2,2);
$y1=substr($mesh1,0,2);
$xmin=$x1+100;
$ymin=$y1*40/60;
$id=1;
for($i=0;$i<320;$i++){
	for($j=0;$j<320;$j++){
		$x=$xmin+($j*1/320)+(1/320/2);
		$y=$ymin+($i*40/60/320)+(40/60/320/2);
		print "$id,$x,$y\n";
		$id++;
	}
}
print "end\n";
