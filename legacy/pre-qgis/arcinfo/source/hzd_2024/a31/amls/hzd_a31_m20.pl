$mesh2 =$ARGV[0];
open(PNT,">pnt.gen") || die "Can't open pnt.gen";
open(POL,">pol.gen") || die "Can't open pol.gen";
$x1=substr($mesh2,2,2);
$x2=substr($mesh2,5,1);
$y1=substr($mesh2,0,2);
$y2=substr($mesh2,4,1);
$id=1;
for($i=0;$i<500;$i++){
	for($j=0;$j<500;$j++){
		$xmin=($x1+100)+($x2*450/3600)+($j*450/500/3600);
		$ymin=($y1*40/60)+($y2*300/3600)+($i*300/500/3600);
		$xmax=$xmin+(450/500/3600);
		$ymax=$ymin+(300/500/3600);
		$xcen=$xmin+(450/500/3600/2);
		$ycen=$ymin+(300/500/3600/2);
		print PNT "$id,$xcen,$ycen\n";
		print POL "$id,$xcen,$ycen\n";
		print POL "$xmin,$ymin\n";
		print POL "$xmin,$ymax\n";
		print POL "$xmax,$ymax\n";
		print POL "$xmax,$ymin\n";
		print POL "$xmin,$ymin\n";
		print POL "end\n";
		$id++;
	}
}
print PNT "end\n";
print POL "end\n";
